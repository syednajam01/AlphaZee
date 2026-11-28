"""Rehearse health-gated releases and rollback on an isolated Compose network."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import RemoteDisconnected
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import Deployer, DeploymentError, atomic_json, migration_args, read_json, run

ROOT = Path(__file__).resolve().parents[2]
FIRST, SECOND = 'a' * 40, 'b' * 40
ORIGIN = 'https://ci.alphazee.tech'

SEED = """
import json
from app.database import SessionLocal
from app.dependencies.auth import cookie_name
from app.models.auth import OwnerCredential
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, SupplierVariant
from app.models.orders import Order, OrderLine
from app.models.suppliers import Supplier, UserAccount
from app.services.passwords import hash_password
from app.services.returns import create_return_request
from app.services.session_store import csrf_token, issue_session
from app.services.store_settings import get_or_create_store_settings

with SessionLocal() as db:
    rules = get_or_create_store_settings(db)
    rules.shipping_rules_configured = True
    rules.shipping_coverage_area = 'All Pakistan'
    rules.standard_shipping_fee_minor = 25000
    collection = Collection(id='sample', slug='sample', name='SAMPLE', is_active=True)
    supplier = Supplier(name='SAMPLE', slug='sample', status='active')
    owner = UserAccount(auth_subject='sample-owner', display_name='SAMPLE', is_active=True)
    db.add_all([collection, supplier, owner])
    db.flush()
    credential = OwnerCredential(user_id=owner.id, username='sample-owner',
        password_hash=hash_password('SAMPLE-rolling-probe-dummy-password'), enabled=True)
    product = Product(id='sample', slug='sample', title='SAMPLE Rollout',
        collection_id=collection.id, status='published', is_active=True,
        stock_management_source='vendor_managed', vendor_id=supplier.id)
    db.add_all([credential, product])
    db.flush()
    variant = Variant(product_id=product.id, sku='SAMPLE-ROLLING', price_minor=200000,
        availability=AvailabilityStatus.AVAILABLE, is_active=True)
    old = Order(order_number='AZ-SAMPLE-ROLLING-REFUND', customer_name='SAMPLE',
        customer_phone='03001234567', shipping_address_line1='SAMPLE Street', shipping_city='Karachi',
        shipping_province='Sindh', payment_method='cod', payment_status='verified', order_status='delivered',
        subtotal_minor=200000, total_minor=200000)
    db.add_all([variant, old])
    db.flush()
    mapping = SupplierVariant(supplier_id=supplier.id, variant_id=variant.id, supplier_cost_minor=100000)
    line = OrderLine(order_id=old.id, variant_id=variant.id, product_title_snapshot='SAMPLE',
        variant_sku_snapshot=variant.sku, quantity=1, unit_price_minor=200000, line_total_minor=200000)
    db.add_all([mapping, line])
    db.flush()
    db.add(InventoryBalance(supplier_variant_id=mapping.id, on_hand=10))
    refund = create_return_request(db, order_id=old.id, order_line_id=line.id, quantity=1,
        return_type='refund_bank_transfer', reason='damaged_defective')
    refund.status = 'completed'
    refund.refund_amount_minor = 50000
    token, _ = issue_session(db, credential)
    result = dict(variant=variant.id, refund=str(refund.id), csrf=csrf_token(token),
        owner_cookie=cookie_name() + '=' + token)
    db.commit()
    print(json.dumps(result))
"""


class Lab(Deployer):
    def request(self, path, body=None, headers=None):
        request = Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'Origin': ORIGIN, 'Content-Type': 'application/json', **(headers or {})})
        with urlopen(request, timeout=8) as response:
            return response.read(), response.headers

    def smoke(self, release):
        try:
            for url in ('/release.json', '/api/v1/release'):
                assert json.loads(self.request(url)[0])['sha'] == release['sha']
            assert json.loads(self.request('/api/v1/ready')[0])['database'] == 'connected'
            assert b'id="app"' in self.request('/admin')[0]
        except (AssertionError, OSError) as error:
            raise DeploymentError('Local ingress did not serve the expected release') from error

    def find_ingress(self, release):
        for _ in range(15):
            address = self.live('port', 'web', '80')
            assert re.fullmatch(r'127\.0\.0\.1:[0-9]+', address)
            self.url = 'http://' + address
            try:
                self.smoke(release)
                return
            except DeploymentError:
                sleep(1)
        raise DeploymentError('Local ingress did not start')

    def set_edge_route(self, edge, target, fallback):
        super().set_edge_route(edge, target, fallback)
        if self.cutover_probe:
            self.cutover_probe()


def observe(lab, stop):
    replies = []
    closed_connections = 0
    while not stop.wait(0.08):
        try:
            response, _ = lab.request('/api/v1/release')
        except RemoteDisconnected:
            # A connection accepted during ingress reload may close before any response.
            # Every replay must succeed and status-code failures remain test failures.
            closed_connections += 1
            response, _ = lab.request('/api/v1/release')
        replies.append(json.loads(response)['sha'])
    return replies, closed_connections


def build_ci_fixtures():
    for suffix, sha in (('a', FIRST), ('b', SECOND)):
        api = f'FROM alphazee-ci-api\nENV RELEASE_SHA={sha}\n'
        web = ('FROM alphazee-ci-web\n'
               f'RUN printf \'{{"sha":"{sha}"}}\\n\' > /srv/release.json\n')
        for role, dockerfile in (('api', api), ('web', web)):
            subprocess.run(['docker', 'build', '--network', 'none', '-t',
                            f'alphazee-rolling-{role}-{suffix}', '-'],
                           input=dockerfile, text=True, check=True)


def main():
    project = 'alphazee-rolling-test-' + secrets.token_hex(5)
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        environment = directory / 'fixture.env'
        environment.write_text('POSTGRES_USER=roll\nPOSTGRES_DB=roll_app\n'
            'POSTGRES_PASSWORD=sample-roll-db-owner-password\n'
            'DATABASE_URL=postgresql://roll:sample-roll-db-owner-password@db:5432/roll_app\n'
            'RUNTIME_DATABASE_URL=postgresql://roll_runtime:sample-roll-runtime-password@db:5432/roll_app\n'
            'SITE_DOMAIN=ci.alphazee.tech\nPRODUCTION_CHECKOUT_ENABLED=true\n', encoding='utf-8')
        ports = directory / 'ports.yml'
        ports.write_text('services:\n  web:\n    environment:\n      SITE_DOMAIN: ":80"\n'
                         '    ports: !override ["127.0.0.1::80"]\n', encoding='utf-8')
        base = str(ROOT / 'compose.prod.yml')
        volumes = {key: f'{project}_{key}' for key in ('pgdata', 'catalog_media', 'caddy_data', 'caddy_config')}
        lab = Lab(dict(state_dir=directory, env_file=environment, project=project, deployment_dir=ROOT,
                       expected_checkout_enabled=True, volumes=volumes))
        lab.cutover_probe = None
        initial_images = directory / 'initial.json'
        atomic_json(initial_images, {'services': {
            **{name: {'image': 'alphazee-rolling-api-a'} for name in ('api', 'migrate', 'media-decoder', 'receipt-decoder')},
            'web': {'image': 'alphazee-rolling-web-a'}}})
        initial_files = [base, str(initial_images), str(ports)]
        lab.config['compose_files'] = initial_files
        first = {'sha': FIRST, 'sequence': 1, 'files': initial_files, 'env_file': str(environment), 'media_decoders': True}
        candidate = None
        try:
            lab.live('up', '-d', '--wait', '--no-build', 'db')
            lab.live(*migration_args())
            first.update(head=lab.database_head(), env_sha256=sha256(environment.read_bytes()).hexdigest())
            for service in ('media-decoder', 'receipt-decoder', 'api', 'web'):
                lab.live('up', '-d', '--no-deps', '--no-build', '--wait', service)
            lab.find_ingress(first)
            seed = json.loads(lab.live('exec', '-T', 'api', 'python', '-c', SEED))
            _, headers = lab.request('/api/v1/orders/checkout-session')
            cookie = SimpleCookie()
            for header in headers.get_all('Set-Cookie'):
                cookie.load(header)
            customer = {'Cookie': '; '.join(value.OutputString().split(';')[0] for value in cookie.values()),
                        'Idempotency-Key': 'chk_' + secrets.token_hex(16)}
            owner = {'Cookie': seed['owner_cookie'], 'X-CSRF-Token': seed['csrf']}
            order = dict(customer_name='SAMPLE', customer_phone='03001234567', shipping_address_line1='SAMPLE Street',
                         shipping_city='Karachi', shipping_province='Sindh', payment_method='cod',
                         expected_total_minor=225000, items=[{'variant_id': seed['variant'], 'quantity': 1}])
            refund = dict(amount_minor=50000, reference='SAMPLE-ROLLING-REFUND', channel='bank_transfer')
            refund_url = f"/api/v1/admin/returns/{seed['refund']}/refund-executions"
            def writes():
                return tuple(json.loads(lab.request(path, body, auth)[0])['id'] for path, body, auth in (
                    ('/api/v1/orders', order, customer), (refund_url, refund, owner)))

            edge = lab.edge()
            run(['docker', 'exec', edge, 'sh', '-ec', 'printf old > /srv/assets/sample-old.txt'])
            release_dir = directory / 'second'
            release_dir.mkdir()
            api, web = 'alphazee-rolling-api-b', 'alphazee-rolling-web-b'
            files = [base, str(lab.override(release_dir, api, web, media_decoders=True))]
            template = release_dir / 'Caddyfile'
            template.write_text(run(['docker', 'run', '--rm', '--network', 'none', '--entrypoint', 'cat', web,
                                     '/etc/caddy/Caddyfile']), encoding='utf-8')
            candidate = lab.prepare_slot(release_dir,
                dict(first, sha=SECOND, sequence=2, files=files, api=api, web=web, edge_template=str(template)),
                'blue', edge)
            stop = Event()
            expected = writes()
            def same_writes():
                assert writes() == expected

            lab.cutover_probe = same_writes
            with ThreadPoolExecutor(max_workers=3) as pool:
                probes = [pool.submit(observe, lab, stop) for _ in range(3)]
                try:
                    initial = {'current': first, 'previous': None}
                    try:
                        lab.finish_rolling(initial, dict(candidate, sha='c' * 40), stage=True)
                    except DeploymentError:
                        assert lab.recover_rolling() == initial
                    else:
                        raise AssertionError('The release accepted a storefront with the wrong revision')
                    lab.finish_rolling({'current': first, 'previous': None}, candidate, stage=True)
                    same_writes()
                    assert lab.edge() == edge
                    asset_bytes, asset_headers = lab.request('/assets/sample-old.txt')
                    assert asset_bytes == b'old' and 'immutable' in asset_headers['Cache-Control']
                    run(['docker', 'exec', edge, 'sh', '-ec', 'printf candidate > "$1/assets/sample-new.txt"',
                         'sample-asset', lab.web_root(candidate)])
                    assert lab.inventory() is None
                    ledger = read_json(lab.rolling_state)
                    # Rehearse a process killed after the edge changes but before promotion is recorded.
                    previous_route = run(['docker', 'exec', edge, 'cat', '/etc/caddy/Caddyfile'])
                    atomic_json(lab.rolling_state, dict(ledger, pending=first, previous_route=previous_route))
                    lab.start_slot(first)
                    lab.set_edge_route(edge, first, candidate)
                    lab.smoke(first)
                    assert lab.recover_rolling()['current']['sha'] == SECOND
                    same_writes()
                    lab.rollback()
                    same_writes()
                    assert lab.edge() == edge
                finally:
                    stop.set()
                samples = [probe.result() for probe in probes]
            replies = [item for result, _ in samples for item in result]
            closed_connections = sum(closed for _, closed in samples)
            assert set(replies) == {FIRST, SECOND}
            assert closed_connections <= 3 * len(probes), f'Unexpected number of closed connections: {closed_connections}'
            counts = lab.live('exec', '-T', 'api', 'python', '-c',
                'from sqlalchemy import func, select; from app.database import SessionLocal; '
                'from app.models.orders import Order; from app.models.finance import RefundExecution; '
                'from app.models.inventory import StockReservation; '
                'db = SessionLocal(); print([db.scalar(select(func.count()).select_from(model)) '
                'for model in (Order, RefundExecution, StockReservation)])')
            assert json.loads(counts) == [2, 1, 1]
            # An independent edge replacement must read the route from its volume.
            lab.live('up', '-d', '--no-deps', '--no-build', '--force-recreate', 'web')
            lab.find_ingress(first)
            assert lab.edge() != edge
            assert lab.request('/assets/sample-new.txt')[0] == b'candidate'
            print(f'PASS: {len(replies)} concurrent ingress probes with {closed_connections} transport retries, '
                  'release, interrupted rollback, edge replacement and retry-safe checkout/refund')
        finally:
            try:
                if candidate:
                    lab.slot_compose(candidate, 'down', '--volumes')
            finally:
                lab.live('down', '--volumes')


if __name__ == '__main__':
    if sys.argv[1:] == ['--build-fixtures']:
        build_ci_fixtures()
    main()
