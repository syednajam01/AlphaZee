"""Rehearse health-gated releases and rollback on an isolated Compose network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from hashlib import sha256
from http.client import HTTPConnection, RemoteDisconnected
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy import Deployer, DeploymentError, atomic_json, migration_args, read_json, run

ROOT = Path(__file__).resolve().parents[2]
FIRST, SECOND = 'a' * 40, 'b' * 40
ORIGIN = 'https://ci.alphazee.tech'
PNG = bytes.fromhex('89504e470d0a1a0a0000000d494844520000000400000004080200000026930929'
                    '0000001349444154789c63fcffff3f030c30c159783900966e0305ed98c7d4'
                    '0000000049454e44ae426082')

SEED = """
import json
from datetime import datetime, timezone
from app.database import SessionLocal
from app.dependencies.auth import cookie_name
from app.models.auth import OwnerCredential
from app.models.catalog import AvailabilityStatus, Collection, Product, Variant
from app.models.inventory import InventoryBalance, SupplierVariant
from app.models.orders import Order, OrderLine
from app.models.suppliers import Supplier, UserAccount
from app.services.passwords import hash_password
from app.services.order_access import cookie_name as order_cookie_name, issue_access
from app.services.returns import create_return_request
from app.services.session_store import csrf_token, issue_session
from app.services.store_settings import get_or_create_store_settings

with SessionLocal() as db:
    rules = get_or_create_store_settings(db)
    rules.shipping_rules_configured = True
    rules.shipping_coverage_area = 'All Pakistan'
    rules.karachi_shipping_fee_minor = 25000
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
    bank = Order(order_number='AZ-SAMPLE-ROLLING-PROOF', customer_name='SAMPLE',
        customer_phone='03001234567', shipping_address_line1='SAMPLE Street', shipping_city='Karachi',
        shipping_province='Sindh', payment_method='bank_transfer', payment_status='pending', order_status='confirmed',
        subtotal_minor=200000, total_minor=200000, payment_instructions_sent_at=datetime.now(timezone.utc))
    db.add_all([variant, old, bank])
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
    _, bank_token = issue_access(db, bank)
    _, other_token = issue_access(db, old)
    result = dict(variant=variant.id, refund=str(refund.id), csrf=csrf_token(token),
        owner_cookie=cookie_name() + '=' + token, bank_id=str(bank.id), bank_number=bank.order_number,
        bank_cookie=order_cookie_name() + '=' + bank_token, other_cookie=order_cookie_name() + '=' + other_token)
    db.commit()
    print(json.dumps(result))
"""


class Lab(Deployer):
    def request(self, path, body=None, headers=None, *, timeout=8):
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        request = Request(self.url + path, data=data,
                          headers={'Origin': ORIGIN, 'Content-Type': 'application/json', **(headers or {})})
        with urlopen(request, timeout=timeout) as response:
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


def verify_upload_contention(lab, seed, owner, writes):
    catalog = '/api/v1/admin/media'
    order = f"/api/v1/orders/{seed['bank_number']}"
    proof = order + '/receipt-file'
    customer = {'Cookie': seed['bank_cookie']}
    upload = b'--sample\r\nContent-Disposition: form-data; name="file"; filename="sample.png"\r\n'
    upload += b'Content-Type: image/png\r\n\r\n' + PNG
    complete = upload + b'\r\n--sample--\r\n'
    form = {'Content-Type': 'multipart/form-data; boundary=sample'}

    def stalled(stack, path, auth):
        connection = stack.enter_context(closing(HTTPConnection(urlsplit(lab.url).netloc, timeout=28)))
        connection.putrequest('POST', path)
        for key, value in {'Origin': ORIGIN, 'Content-Length': str(2 * 1024**2), **form, **auth}.items():
            connection.putheader(key, value)
        connection.endheaders(upload + b'x' * 128 * 1024)
        return connection, monotonic()

    def expect_rejection(path, body, auth, code):
        try:
            lab.request(path, body, auth)
        except HTTPError as error:
            with error:
                assert error.code == code, (path, error.code)
                if code == 503:
                    assert error.headers['Retry-After'] == '2'
            return
        raise AssertionError(f'{path} should have returned {code}')

    def proof_upload():
        return json.loads(lab.request(proof, complete, form | customer, timeout=30)[0])['receipts'][0]

    def assert_expired(connections):
        outcomes = []
        for connection, started in connections:
            try:
                connection.sock.settimeout(max(1, 28 - (monotonic() - started)))
                response = connection.getresponse()
            except (RemoteDisconnected, ConnectionResetError):
                # An HTTP/1 connection can close while the sender still owes body bytes.
                outcomes.append('connection closed')
            else:
                with response:
                    # The edge can return its own gateway timeout when the
                    # request is still incomplete at the ingress deadline.
                    assert response.status in (408, 504), response.status
                    outcomes.append(str(response.status))
            assert monotonic() - started < 30, 'Incomplete request exceeded the ingress fixture deadline'
        print('PASS: stalled uploads ended within the ingress deadline (' + ', '.join(outcomes) + ')')

    with ExitStack() as stack:
        catalog_uploads = [stalled(stack, catalog, owner) for _ in range(2)]
        sleep(0.2)
        expect_rejection(catalog, complete, owner | form, 503)
        start = monotonic()
        with ThreadPoolExecutor(max_workers=5) as pool:
            expired = pool.submit(assert_expired, catalog_uploads)
            payment = [pool.submit(proof_upload) for _ in range(2)]
            commerce = pool.submit(writes)
            export = pool.submit(lab.request, '/api/v1/admin/reports/orders/exports', {}, owner)
            expected = commerce.result(timeout=8)
            commerce_elapsed = monotonic() - start
            first, second = (result.result(timeout=30) for result in payment)
            assert first['id'] == second['id']
            job = json.loads(export.result(timeout=8)[0])['id']
            elapsed = monotonic() - start
            expired.result(timeout=30)
    print(f'PASS: checkout/refund completed in {commerce_elapsed:.3f}s with stalled catalog uploads; '
          f'checkout, refund, duplicate proof and export enqueue finished in {elapsed:.3f}s')

    with ExitStack() as stack:
        receipts = [stalled(stack, proof, customer) for _ in range(2)]
        sleep(0.2)
        expect_rejection(proof, complete, form | customer, 503)
        start = monotonic()
        with ThreadPoolExecutor(max_workers=3) as pool:
            expired = pool.submit(assert_expired, receipts)
            media = pool.submit(lab.request, catalog, complete, owner | form, timeout=45)
            commerce = pool.submit(writes)
            assert commerce.result(timeout=8) == expected
            commerce_elapsed = monotonic() - start
            assert json.loads(media.result(timeout=45)[0])['state'] == 'ready'
            media_elapsed = monotonic() - start
            expired.result(timeout=30)
    print(f'PASS: checkout/refund replay completed in {commerce_elapsed:.3f}s with stalled receipt uploads; '
          f'catalog publish finished in {media_elapsed:.3f}s')

    assert lab.request(first['receipt_image_url'], headers=customer)[0] == PNG
    expect_rejection(first['receipt_image_url'], None, {'Cookie': seed['other_cookie']}, 404)
    assert lab.request(f"/api/v1/admin/orders/payment-evidence/{first['id']}", headers=owner)[0] == PNG
    verify_url = f"/api/v1/admin/orders/{seed['bank_id']}/verify-payment?receipt_id={first['id']}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        verification = pool.submit(lab.request, verify_url, {}, owner)
        assert pool.submit(proof_upload).result(timeout=8)['id'] == first['id']
        assert json.loads(verification.result(timeout=8)[0])['payment_status'] == 'verified'
    new_reference = (upload + b'\r\n--sample\r\nContent-Disposition: form-data; name="bank_reference"'
                     b'\r\n\r\nSAMPLE-LATE\r\n--sample--\r\n')
    expect_rejection(proof, new_reference, form | customer, 409)
    for _ in range(20):
        try:
            report, _ = lab.request(f'/api/v1/admin/reports/orders/exports/{job}/download', headers=owner)
        except HTTPError as error:
            with error:
                if error.code != 409:
                    raise
            sleep(0.5)
        else:
            assert b'Order Number' in report
            break
    else:
        raise AssertionError('The queued export did not finish')
    return expected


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
            'MIGRATION_DATABASE_URL=postgresql://roll_migrate:sample-roll-migration-password@db:5432/roll_app\n'
            'RUNTIME_DATABASE_URL=postgresql://roll_runtime:sample-roll-runtime-password@db:5432/roll_app\n'
            'REDIS_PASSWORD=sample-roll-redis-password\n'
            'SITE_DOMAIN=ci.alphazee.tech\nPRODUCTION_CHECKOUT_ENABLED=true\n', encoding='utf-8')
        ports = directory / 'ports.yml'
        ports.write_text('services:\n  web:\n    environment:\n      SITE_DOMAIN: ":80"\n'
                         '      ALPHAZEE_EDGE_BODY_IDLE: "22s"\n'
                         '    ports: !override ["127.0.0.1::80"]\n', encoding='utf-8')
        base = str(ROOT / 'compose.prod.yml')
        volumes = {key: f'{project}_{key}' for key in ('pgdata', 'catalog_media', 'caddy_data', 'caddy_config')}
        lab = Lab(dict(state_dir=directory, env_file=environment, project=project, deployment_dir=ROOT,
                       expected_checkout_enabled=True, volumes=volumes))
        lab.cutover_probe = None
        initial_images = directory / 'initial.json'
        atomic_json(initial_images, {'services': {
            **{name: {'image': 'alphazee-rolling-api-a'} for name in ('migrate', 'media-decoder', 'receipt-decoder')},
            'api': {'image': 'alphazee-rolling-api-a', 'environment': {'UPLOAD_BODY_IDLE_TIMEOUT_SECONDS': '20'}},
            'web': {'image': 'alphazee-rolling-web-a'}}})
        initial_files = [base, str(initial_images), str(ports)]
        lab.config['compose_files'] = initial_files
        first = {'sha': FIRST, 'sequence': 1, 'files': initial_files, 'env_file': str(environment), 'media_decoders': True, 'redis': True}
        candidate = None
        try:
            lab.live('up', '-d', '--wait', '--no-build', 'db')
            lab.live(*migration_args())
            first.update(head=lab.database_head(), env_sha256=sha256(environment.read_bytes()).hexdigest())
            for service in ('redis', 'media-decoder', 'receipt-decoder', 'api', 'web'):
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
            expected = verify_upload_contention(lab, seed, owner, writes)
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
                'from app.models.orders import Order, PaymentReceipt; from app.models.finance import RefundExecution; '
                'from app.models.inventory import StockReservation; '
                'db = SessionLocal(); print([db.scalar(select(func.count()).select_from(model)) '
                'for model in (Order, RefundExecution, StockReservation, PaymentReceipt)])')
            assert json.loads(counts) == [3, 1, 1, 1]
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
