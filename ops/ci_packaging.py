"""Validate production Compose and its preflight using synthetic credentials only."""
import json
import os
import subprocess
from pathlib import Path
import secrets
import tempfile

from deploy import migration_args


DECODER_SMOKE = """
from io import BytesIO
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

from app.config import settings
from app.services import media_storage
from app.services.decoder_client import read_header
from app.services.owner_catalog import CatalogError
from app.services.payment_evidence import validate_payment_evidence

with TemporaryDirectory() as tmp:
    directory = Path(tmp)
    photo = directory / 'photo.heic'
    receipt = directory / 'receipt.png'
    clip = directory / 'video.mov'
    poster = directory / 'poster.jpg'
    rendition = directory / 'card.webp'
    subprocess.run([sys.executable, '-c',
        'from PIL import Image; from pillow_heif import from_pillow; import sys; '
        'image = Image.new("RGB", (96, 64), "blue"); '
        'from_pillow(image).save(sys.argv[1]); image.save(sys.argv[2])',
        str(photo), str(receipt)], check=True)
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=60000/1001:d=0.5',
        '-c:v', 'libx265', '-x265-params', 'pools=1:frame-threads=1:log-level=error',
        '-pix_fmt', 'yuv420p10le', '-color_primaries', 'bt2020', '-color_trc', 'arib-std-b67',
        '-colorspace', 'bt2020nc', '-tag:v', 'hvc1', str(clip)], check=True)
    original = receipt.read_bytes()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as blocker:
        blocker.settimeout(5)
        blocker.connect(settings.catalog_decoder_socket)
        with blocker.makefile('rb') as frame:
            assert read_header(frame)['status'] == 'ready'
            assert validate_payment_evidence(BytesIO(original)) == (original, 'image/png')
            try:
                media_storage.validate(photo, 'image', '.heic')
            except CatalogError as error:
                assert error.status == 503 and error.detail['code'] == 'decoder_busy'
            else:
                raise AssertionError('Unexpected decode during saturation')
    import time
    for attempt in range(10):
        try:
            meta, extension = media_storage.validate(photo, 'image', '.heic', optimize=True)
            break
        except CatalogError as error:
            assert error.detail['code'] == 'decoder_busy' and attempt < 9
            time.sleep(0.1)
    assert extension == '.webp' and (meta['width'], meta['height']) == (96, 64)
    media_storage.prepare_image_variant(photo, rendition, 'card')
    assert rendition.read_bytes()[:4] == b'RIFF'
    meta, extension = media_storage.validate(clip, 'video', '.mov', optimize=True)
    assert extension == '.mp4' and 400 <= meta['duration_ms'] <= 600
    assert media_storage.extract_video_poster(clip, poster)
    assert poster.read_bytes()[:2] == bytes.fromhex('ffd8')
    assert not any(module.startswith('PIL') or module == 'pillow_heif' for module in sys.modules)
print('PASS: isolated HEIF, HDR HEVC, variants, poster, payment proof and capacity separation')
"""


def verify_decoders(command, env):
    services = ('media-decoder', 'receipt-decoder')
    subprocess.run(command + ['up', '-d', '--wait', '--no-build', *services], env=env, check=True)
    for service in services:
        container = subprocess.check_output(command + ['ps', '-q', service], env=env, text=True).strip()
        info = json.loads(subprocess.check_output(['docker', 'inspect', container], text=True))[0]
        host = info['HostConfig']
        assert host['NetworkMode'] == 'none' and host['ReadonlyRootfs'] and host['CapDrop'] == ['ALL']
        assert 'no-new-privileges:true' in host['SecurityOpt'] and host['PidsLimit'] == 64
        assert info['Config']['User'] == '10001:10001' and host['Memory'] > 0 and host['NanoCpus'] > 0
        assert {item['Destination'] for item in info['Mounts']} <= {
            '/var/run/alphazee-decoder', '/var/lib/alphazee-decoder',
        }
        assert not any(name.startswith(('DATABASE_', 'POSTGRES_', 'BANK_', 'AZURE_', 'CATALOG_UPLOAD_'))
                       for name in info['Config']['Env'])
    run_api = command + ['run', '--rm', '--no-deps', 'api', 'python', '-c']
    subprocess.run(run_api + [DECODER_SMOKE], env=env, check=True)
    subprocess.run(command + ['stop', 'receipt-decoder'], env=env, check=True)
    subprocess.run(run_api + [
        'from io import BytesIO; from fastapi import HTTPException; '
        'from app.services.payment_evidence import validate_payment_evidence; '
        'import sys\n'
        'try: validate_payment_evidence(BytesIO(b"offline"))\n'
        'except HTTPException as error: assert error.status_code == 503\n'
        'else: raise AssertionError("Expected decoder failure")\n'
        'assert "PIL" not in sys.modules; print("PASS: receipt decoder stop fails closed")',
    ], env=env, check=True)
    subprocess.run(command + ['up', '-d', '--wait', '--no-build', 'receipt-decoder'], env=env, check=True)
    subprocess.run(run_api + [DECODER_SMOKE], env=env, check=True)


def main():
    api_image = os.environ.get('ALPHAZEE_CI_API_IMAGE', 'alphazee-ci-api')
    env = dict(os.environ, COMPOSE_PROJECT_NAME='alphazee-ci-packaging',
               POSTGRES_USER='ci', POSTGRES_PASSWORD='ci-only-password-long-enough', POSTGRES_DB='ci_app',
               DATABASE_URL='postgresql://ci:ci-only-password-long-enough@db:5432/ci_app',
               RUNTIME_DATABASE_URL='postgresql://ci_runtime:separate-runtime-password-ci-only@db:5432/ci_app',
               SITE_DOMAIN='ci.alphazee.tech', APP_ENV='production', DEBUG='false',
               TEST_CHECKOUT_ENABLED='false', ALLOWED_ORIGINS='https://ci.alphazee.tech',
               PRODUCTION_CHECKOUT_ENABLED='false')
    def validate(values):
        subprocess.run(['docker', 'compose', '-f', 'compose.prod.yml', 'config', '--quiet'], env=values, check=True)
        args = ['docker', 'run', '--rm']
        for key in ('POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB', 'DATABASE_URL', 'SITE_DOMAIN',
                    'APP_ENV', 'DEBUG', 'TEST_CHECKOUT_ENABLED', 'ALLOWED_ORIGINS', 'PRODUCTION_CHECKOUT_ENABLED',
                    'RUNTIME_DATABASE_URL'):
            args += ['-e', key]
        return subprocess.run(args + [api_image, 'python', 'scripts/check_production_deployment.py'],
                              env=values, capture_output=True).returncode
    assert validate(env) == 0, 'Valid production fixture rejected'
    assert validate(dict(env, DEBUG='true')) != 0, 'Debug deployment accepted'
    assert validate(dict(env, TEST_CHECKOUT_ENABLED='true')) != 0, 'Test checkout accepted'
    assert validate(dict(env, POSTGRES_PASSWORD='weak')) != 0, 'Mismatched credentials accepted'
    assert validate(dict(env, RUNTIME_DATABASE_URL=env['DATABASE_URL'])) != 0, 'Owner credentials accepted as API role'
    run = ['docker', 'run', '--rm']
    for name in ('DATABASE_URL', 'APP_ENV', 'DEBUG', 'TEST_CHECKOUT_ENABLED', 'PRODUCTION_CHECKOUT_ENABLED', 'ALLOWED_ORIGINS', 'SITE_DOMAIN'):
        run += ['-e', name]
    subprocess.run(run + [api_image, 'python', '-c',
        'from app.main import app; from alembic.config import Config; from alembic.script import ScriptDirectory; '
        'assert str(app.url_path_for("release_revision")) == "/api/v1/release"; '
        'assert len(ScriptDirectory.from_config(Config("alembic.ini")).get_heads()) == 1; print("PASS: production API imports and migration discovery")'],
        env=env, check=True)
    # Exercise the actual production migration CLI against a fresh, private Docker DB.
    # This catches invalid Compose options that mocked orchestration tests cannot detect.
    with tempfile.TemporaryDirectory() as temporary:
        override = Path(temporary) / 'images.json'
        services = {name: {'image': api_image} for name in ('api', 'migrate', 'media-decoder', 'receipt-decoder')}
        services['web'] = {'image': 'alphazee-ci-web'}
        override.write_text(json.dumps({'services': services}))
        project = 'alphazee-package-test-' + secrets.token_hex(6)
        command = ['docker', 'compose', '--project-name', project, '-f', 'compose.prod.yml', '-f', str(override)]
        try:
            subprocess.run(command + ['up', '-d', '--wait', 'db'], env=env, check=True)
            subprocess.run(command + migration_args(), env=env, check=True)
            subprocess.run(command + ['run', '--rm', '--no-deps', 'api', 'python', '-c',
                'from sqlalchemy import text; from app.database import engine; '
                'db = engine.connect(); '
                'assert db.scalar(text("SELECT current_user")) == "ci_runtime"; '
                'assert not db.scalar(text("SELECT has_schema_privilege(current_user, \'public\', \'CREATE\')")); '
                'assert not db.scalar(text("SELECT has_table_privilege(current_user, \'public.alembic_version\', \'UPDATE\')")); '
                'assert db.scalar(text("SELECT has_table_privilege(current_user, \'public.orders\', \'INSERT\')")); '
                'db.close(); print("PASS: API can write application data with its dedicated runtime role")'], env=env, check=True)
            print('PASS: real production migration container completed on a disposable Compose database')
            verify_decoders(command, env)
        finally:
            # Only this randomly created packaging-test project, never the live project.
            subprocess.run(command + ['down', '--volumes'], env=env, check=True)
    print('PASS: production image preflight and unsafe configuration rejection')

if __name__ == '__main__':
    main()
