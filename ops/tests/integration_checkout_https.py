"""Rehearse production-mode checkout in Chromium over isolated Caddy HTTPS."""
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import migration_args


ROOT = Path(__file__).resolve().parents[2]
HOST = 'checkout.alphazee.test'
SEED = """
import os

from app.database import SessionLocal
from app.models.auth import OwnerCredential
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, SupplierVariant
from app.models.suppliers import Supplier, UserAccount
from app.services.passwords import hash_password
from app.services.store_settings import get_or_create_store_settings

with SessionLocal() as db:
    rules = get_or_create_store_settings(db)
    rules.shipping_rules_configured = True
    rules.shipping_coverage_area = 'All Pakistan'
    rules.karachi_shipping_fee_minor = 25000
    rules.standard_shipping_fee_minor = 25000
    collection = Collection(id='sample', slug='sample', name='SAMPLE', is_active=True)
    supplier = Supplier(name='SAMPLE', slug='sample', status='active')
    owner = UserAccount(auth_subject='sample-checkout-owner', display_name='SAMPLE', is_active=True)
    db.add_all([collection, supplier, owner])
    db.flush()
    db.add(OwnerCredential(user_id=owner.id, username='sample-owner',
        password_hash=hash_password(os.environ['CHECKOUT_FIXTURE_OWNER_PASSWORD']), enabled=True))
    for slug in ('sample-hardening-tee', 'sample-hardening-start'):
        product = Product(id=slug, slug=slug, title='SAMPLE Checkout', collection_id=collection.id,
            status='published', is_active=True, stock_management_source='vendor_managed', vendor_id=supplier.id)
        db.add(product)
        db.flush()
        variant = Variant(product_id=product.id, sku=slug, price_minor=200000,
            availability=AvailabilityStatus.AVAILABLE, is_active=True)
        db.add(variant)
        db.flush()
        mapping = SupplierVariant(supplier_id=supplier.id, variant_id=variant.id, supplier_cost_minor=100000)
        db.add(mapping)
        db.flush()
        db.add(InventoryBalance(supplier_variant_id=mapping.id, on_hand=1))
    db.commit()
"""


def verify_postgres(compose):
    results = compose('exec', '-T', 'db', 'psql', '-XAt', '-v', 'ON_ERROR_STOP=1', '-U', 'checkout_fixture',
                      '-d', 'checkout_fixture', '-c', """
        SELECT json_build_object(
            'orders', (SELECT count(*) FROM orders),
            'holds', (SELECT count(*) FROM stock_reservations WHERE stage = 'held'),
            'grants', (SELECT count(*) FROM order_access_grants),
            'sessions', (SELECT count(*) FROM order_access_sessions),
            'revoked_grants', (SELECT count(*) FROM order_access_grants WHERE revoked_at IS NOT NULL),
            'revoked_sessions', (SELECT count(*) FROM order_access_sessions WHERE revoked_at IS NOT NULL),
            'closed_attempts', (SELECT count(*) FROM abandoned_checkout_attempts)
        )
    """, capture=True)
    assert json.loads(results) == {
        'orders': 2, 'holds': 2, 'grants': 2, 'sessions': 2, 'revoked_grants': 1,
        'revoked_sessions': 1, 'closed_attempts': 1,
    }
    print('PASS: PostgreSQL retained exactly two orders, two holds, two grants and two sessions')


def main():
    passwords = {role: secrets.token_hex(20) for role in ('owner', 'migrate', 'runtime')}
    env = dict(os.environ, SITE_DOMAIN=HOST, PRODUCTION_CHECKOUT_ENABLED='true',
               POSTGRES_USER='checkout_fixture', POSTGRES_DB='checkout_fixture', POSTGRES_PASSWORD=passwords['owner'],
               REDIS_PASSWORD=secrets.token_hex(20),
               HTTPS_TEST_ORIGIN=f'https://{HOST}', CHECKOUT_FIXTURE_OWNER_PASSWORD=secrets.token_hex(20),
               BANK_NAME='', BANK_ACCOUNT_TITLE='', BANK_ACCOUNT_NUMBER='', BANK_IBAN='', CATALOG_UPLOAD_ACCOUNT='')
    for key, role, login in (('DATABASE_URL', 'owner', 'checkout_fixture'),
                             ('MIGRATION_DATABASE_URL', 'migrate', 'checkout_fixture_migrator'),
                             ('RUNTIME_DATABASE_URL', 'runtime', 'checkout_fixture_runtime')):
        env[key] = f'postgresql://{login}:{passwords[role]}@db:5432/checkout_fixture'

    project = 'alphazee-checkout-https-' + secrets.token_hex(6)
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        edge = directory / 'Caddyfile'
        template = (ROOT / 'frontend/Caddyfile').read_text(encoding='utf-8')
        site = '{$SITE_DOMAIN} {'
        assert template.count(site) == 1
        edge.write_text(template.replace(site, site + '\n\ttls internal'), encoding='utf-8')
        env['HTTPS_TEST_CADDYFILE'] = edge.as_posix()
        override = directory / 'checkout-https.yml'
        override.write_text("""
services:
  migrate:
    image: alphazee-ci-api
  api:
    image: alphazee-ci-api
    environment:
      ALLOWED_ORIGINS: ${HTTPS_TEST_ORIGIN}
  media-decoder:
    image: alphazee-ci-api
  receipt-decoder:
    image: alphazee-ci-api
  web:
    image: alphazee-ci-web
    ports: !override ["127.0.0.1::443"]
    volumes:
      - type: bind
        source: ${HTTPS_TEST_CADDYFILE}
        target: /etc/caddy/Caddyfile
        read_only: true
""", encoding='utf-8')
        command = ['docker', 'compose', '--project-name', project, '-f', 'compose.prod.yml', '-f', str(override)]

        def compose(*args, capture=False):
            return subprocess.run(command + list(args), cwd=ROOT, env=env, check=True, text=True,
                                  stdout=subprocess.PIPE if capture else None).stdout

        try:
            compose('up', '-d', '--no-deps', '--no-build', 'web')
            address = compose('port', 'web', '443', capture=True).strip()
            assert re.fullmatch(r'127\.0\.0\.1:[0-9]+', address), 'Test TLS must be bound only to loopback'
            port = address.rsplit(':', 1)[1]
            env['HTTPS_TEST_ORIGIN'] = f'https://{HOST}:{port}'
            compose('up', '-d', '--wait', '--no-build', 'db', 'redis', 'media-decoder', 'receipt-decoder')
            compose(*migration_args())
            compose('up', '-d', '--no-deps', '--wait', '--no-build', 'api')
            compose('exec', '-T', '-e', 'CHECKOUT_FIXTURE_OWNER_PASSWORD', 'api', 'python', '-c', SEED)

            ca = directory / 'fixture-ca.pem'
            for _ in range(15):
                certificate = subprocess.run(command + ['exec', '-T', 'web', 'cat',
                    '/data/caddy/pki/authorities/local/root.crt'], cwd=ROOT, env=env, capture_output=True)
                if certificate.returncode == 0:
                    ca.write_bytes(certificate.stdout)
                    break
                sleep(1)
            else:
                raise RuntimeError('Caddy did not create the local fixture CA')
            browser_env = dict(os.environ, CHECKOUT_HTTPS_TEST_PORT=port, CHECKOUT_HTTPS_TEST_CA=str(ca),
                               CHECKOUT_FIXTURE_OWNER_PASSWORD=env['CHECKOUT_FIXTURE_OWNER_PASSWORD'])
            subprocess.run(['node', 'ops/checkout_https_smoke.cjs'], cwd=ROOT, env=browser_env,
                           check=True, timeout=150)
            verify_postgres(compose)
        finally:
            # This command names only the disposable test project created above.
            compose('down', '--volumes')


if __name__ == '__main__':
    main()
