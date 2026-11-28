"""Bounded file transfer to a local media decoder."""
from contextlib import contextmanager
import json
import socket

from app.services.catalog_errors import CatalogError

CHUNK_BYTES = 1024 * 1024
HEADER_BYTES = 4096


def read_header(stream):
    frame = stream.readline(HEADER_BYTES + 1)
    if not frame.endswith(b'\n') or len(frame) > HEADER_BYTES:
        raise ValueError('Invalid decoder frame')
    value = json.loads(frame)
    if not isinstance(value, dict):
        raise ValueError('Invalid decoder frame')
    return value


def write_header(connection, value):
    data = json.dumps(value, separators=(',', ':')).encode() + b'\n'
    if len(data) > HEADER_BYTES:
        raise ValueError('Oversized decoder frame')
    connection.sendall(data)


def send_file(connection, source, size):
    remaining = size
    while remaining:
        chunk = source.read(min(remaining, CHUNK_BYTES))
        if not chunk:
            raise ValueError('Incomplete decoder file')
        connection.sendall(chunk)
        remaining -= len(chunk)


def receive_file(stream, destination, size, digest=None):
    remaining = size
    while remaining:
        chunk = stream.read(min(remaining, CHUNK_BYTES))
        if not chunk:
            raise ValueError('Incomplete decoder file')
        destination.write(chunk)
        if digest is not None:
            digest.update(chunk)
        remaining -= len(chunk)


def decoder_socket(role):
    from app.config import settings

    path = getattr(settings, f'{role}_decoder_socket')
    if not path and settings.media_decoder_required:
        raise unavailable()
    return path


def unavailable():
    return CatalogError('decoder_unavailable', 'Media processing is temporarily unavailable. Try again shortly.', 503)


@contextmanager
def decode(socket_path, source, size, operation, timeout, **options):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(10)
            connection.connect(socket_path)
            with connection.makefile('rb') as stream:
                status = read_header(stream).get('status')
                if status == 'busy':
                    raise CatalogError('decoder_busy', 'Media processing is busy. Try again shortly.', 503)
                if status != 'ready':
                    raise ValueError('Invalid decoder handshake')
                write_header(connection, dict(operation=operation, size=size, **options))
                connection.settimeout(60)
                send_file(connection, source, size)
                connection.settimeout(timeout)
                response = read_header(stream)
                if response.get('status') == 'invalid':
                    code, message, status = (response[k] for k in ('code', 'message', 'http_status'))
                    if not isinstance(code, str) or not isinstance(message, str) or status not in (400, 413, 422, 503):
                        raise ValueError('Invalid decoder error')
                    raise CatalogError(code, message, status)
                if response.get('status') != 'ok':
                    raise ValueError('Invalid decoder response')
                connection.settimeout(60)
                yield response, stream
                if stream.read(1):
                    raise ValueError('Unexpected decoder payload')
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        raise unavailable() from None


def receive_output(stream, target, size, limit, checksum=None):
    if type(size) is not int or not 0 < size <= limit:
        raise ValueError('Invalid decoder output length')
    from hashlib import sha256
    digest = sha256() if checksum is not None else None
    with target.open('xb') as destination:
        receive_file(stream, destination, size, digest)
    if digest is not None and digest.hexdigest() != checksum:
        raise ValueError('Invalid decoder checksum')
