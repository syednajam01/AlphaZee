"""Real Docker PostgreSQL restore with SAMPLE data and mocked Blob transport only."""
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import deploy
import verify_restore


def main():
    project = 'alphazee-restore-fixture-' + secrets.token_hex(5)
    source = project + '-db'
    created = False
    original_read_text = Path.read_text
    try:
        deploy.run(['docker','run','-d','--name',source,'--network','none','--memory','256m',
                    '--label','com.docker.compose.project='+project,'--label','com.docker.compose.service=db',
                    '--tmpfs','/var/lib/postgresql/data:rw,size=128m','-e','POSTGRES_USER=restore',
                    '-e','POSTGRES_DB=restore_test','-e','POSTGRES_HOST_AUTH_METHOD=trust','postgres:16-alpine'])
        created = True
        for attempt in range(40):
            try:
                deploy.run(['docker','exec',source,'sh','-c','test "$(head -n1 "$PGDATA/postmaster.pid")" = 1 && pg_isready -U restore -d restore_test'])
                break
            except deploy.DeploymentError:
                if attempt==39: raise
                time.sleep(1)
        key='a'*32+'.png'; content=b'SAMPLE restore fixture'; checksum=hashlib.sha256(content).hexdigest()
        publishing_key='b'*32+'.png'
        sql="CREATE TABLE alembic_version(version_num text); INSERT INTO alembic_version VALUES ('a81f92c6d430'); CREATE TABLE media_assets(state text,storage_key text,byte_size bigint,checksum text); CREATE TABLE sample_orders(id int); INSERT INTO sample_orders VALUES (1); "
        sql+=f"INSERT INTO media_assets VALUES ('ready','{key}',{len(content)},'{checksum}');"
        sql+="CREATE TABLE catalog_uploads(id text,state text); INSERT INTO catalog_uploads VALUES ('sample-job','processing');"
        deploy.run(['docker','exec',source,'psql','-v','ON_ERROR_STOP=1','-U','restore','-d','restore_test','-c',sql])
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary); blobs=root/'sample-blobs';blobs.mkdir()
            media = root / 'fixture-media'; (media / 'objects').mkdir(parents=True)
            (media / 'objects' / key).write_bytes(content)
            backup = object.__new__(deploy.Deployer)
            backup.config = {'compose_files': []}
            backup.compose_command = lambda *_: ['docker', 'exec', '-i', source, 'psql', '-XqAt',
                                                  '-v', 'ON_ERROR_STOP=1', '-U', 'restore', '-d', 'restore_test']

            def dump_with_concurrent_order(*args, output=None):
                deploy.run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-c',
                            'INSERT INTO sample_orders VALUES (2)'])
                lock = deploy.run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-Atc',
                                   'SELECT pg_try_advisory_xact_lock(7814620193981)'])
                assert lock == 't', 'The backup held the catalog publisher lock during pg_dump'
                (media / 'objects' / publishing_key).write_bytes(content)
                deploy.run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-c',
                            f"UPDATE media_assets SET state='deleted'; "
                            f"INSERT INTO media_assets VALUES ('ready','{publishing_key}',{len(content)},'{checksum}'); "
                            f"UPDATE catalog_uploads SET state='ready'"])
                (media / 'objects' / key).unlink()
                finished = deploy.run(['docker','exec',source,'pg_dump','-U','restore','-d','restore_test',
                                       '-Fc',f'--snapshot={args[-1]}'],output=output)
                return finished

            backup.live = dump_with_concurrent_order
            backup.capture_online_backup(blobs, media)
            with (blobs / 'database.dump').open('rb') as saved:
                restored_sql = deploy.run(['docker','exec','-i',source,'pg_restore','-a','-t','sample_orders','-f','-'], stdin=saved)
            assert '\n1\n\\.' in restored_sql and '\n2\n' not in restored_sql
            with (blobs / 'database.dump').open('rb') as saved:
                restored_job = deploy.run(['docker','exec','-i',source,'pg_restore','-a','-t','catalog_uploads','-f','-'], stdin=saved)
            assert '\nsample-job\tprocessing\n' in restored_job
            receipt={'reference':'sampleaccount/sample-backups/sample-set','database_snapshot_and_media_lock':True,
                     'schema_head':'a81f92c6d430','database_bytes':16*1024**2,'media_bytes':len(content)}
            (blobs/'receipt.json').write_text(json.dumps(receipt))
            config={'state_dir':str(root),'project':project,'backup_storage_account':'sampleaccount',
                    'backup_container':'sample-backups','restore_proof':str(root/'proof.json')}
            real_run=deploy.run
            def commands(args,**kwargs):
                if args[0]!='az': return real_run(args,**kwargs)
                if args[1:4]==['storage','blob','download']:
                    name=Path(args[args.index('--name')+1]).name
                    shutil.copyfile(blobs/name,args[args.index('--file')+1])
                return ''
            def read_text(path,*args,**kwargs):
                return 'MemAvailable: 2097152 kB\n' if path.as_posix()=='/proc/meminfo' else original_read_text(path,*args,**kwargs)
            with patch.object(verify_restore,'run',side_effect=commands),patch.object(Path,'read_text',read_text):
                proof=verify_restore.verify(config,receipt['reference'],True)
            assert proof['ready_media_verified']==1 and proof['restored_tables']==4
            assert json.loads((root/'proof.json').read_text())['restored_database_and_media'] is True
            assert real_run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-tAc','SELECT count(*) FROM sample_orders'])=='2'
            assert real_run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-tAc',
                             f"SELECT state FROM media_assets WHERE storage_key='{key}'"]) == 'deleted'
            assert real_run(['docker','exec',source,'psql','-U','restore','-d','restore_test','-tAc',
                             'SELECT state FROM catalog_uploads']) == 'ready'
            assert not list(media.glob('.backup-*'))
            print('PASS: isolated restore retained the database and media snapshot during concurrent order and media changes. Blob transport was synthetic.')
    finally:
        if created: deploy.run(['docker','rm','-f',source])


if __name__=='__main__':main()
