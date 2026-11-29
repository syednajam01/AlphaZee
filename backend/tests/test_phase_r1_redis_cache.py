"""Phase R1 tests for resilient fail-open Redis cache client & config."""

from __future__ import annotations

import logging
import socket
import threading
import time

from app.config import settings
from app.request_context import get_runtime_telemetry
from app.services import cache


class _MiniRespServer:
    """Minimal RESP2 TCP server for testing real redis-py client round-trips."""

    def __init__(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self.port = self._sock.getsockname()[1]
        self._stop = False
        self._lock = threading.Lock()
        self.store: dict[bytes, bytes] = {}
        self.ttls: dict[bytes, int] = {}
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop = True
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2)

    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    def _read_line(self, buf: bytearray, conn: socket.socket) -> bytes | None:
        while b"\r\n" not in buf:
            chunk = conn.recv(4096)
            if not chunk:
                return None
            buf.extend(chunk)
        idx = buf.index(b"\r\n")
        line = bytes(buf[:idx])
        del buf[: idx + 2]
        return line

    def _read_exact(self, buf: bytearray, conn: socket.socket, count: int) -> bytes | None:
        while len(buf) < count:
            chunk = conn.recv(4096)
            if not chunk:
                return None
            buf.extend(chunk)
        data = bytes(buf[:count])
        del buf[:count]
        return data

    def _read_command(self, buf: bytearray, conn: socket.socket) -> list[bytes] | None:
        header = self._read_line(buf, conn)
        if header is None:
            return None
        if not header.startswith(b"*"):
            return header.split()
        count = int(header[1:])
        parts: list[bytes] = []
        for _ in range(count):
            size_line = self._read_line(buf, conn)
            if size_line is None or not size_line.startswith(b"$"):
                return None
            length = int(size_line[1:])
            payload = self._read_exact(buf, conn, length + 2)
            if payload is None:
                return None
            parts.append(payload[:-2])
        return parts

    def _encode_bulk(self, value: bytes | None) -> bytes:
        if value is None:
            return b"$-1\r\n"
        return b"$" + str(len(value)).encode() + b"\r\n" + value + b"\r\n"

    def _handle_conn(self, conn: socket.socket) -> None:
        buf = bytearray()
        try:
            while not self._stop:
                cmd = self._read_command(buf, conn)
                if not cmd:
                    break
                op = cmd[0].upper()
                if op == b"HELLO":
                    conn.sendall(b"-ERR unknown command\r\n")
                elif op in (b"CLIENT", b"AUTH", b"SELECT"):
                    conn.sendall(b"+OK\r\n")
                elif op == b"PING":
                    conn.sendall(b"+PONG\r\n")
                elif op == b"GET":
                    with self._lock:
                        val = self.store.get(cmd[1])
                    conn.sendall(self._encode_bulk(val))
                elif op == b"MGET":
                    with self._lock:
                        vals = [self.store.get(key) for key in cmd[1:]]
                    out = bytearray(b"*" + str(len(vals)).encode() + b"\r\n")
                    for val in vals:
                        out.extend(self._encode_bulk(val))
                    conn.sendall(bytes(out))
                elif op == b"SET":
                    key, val = cmd[1], cmd[2]
                    ex = None
                    if len(cmd) >= 5 and cmd[3].upper() == b"EX":
                        ex = int(cmd[4])
                    with self._lock:
                        self.store[key] = val
                        if ex is not None:
                            self.ttls[key] = ex
                    conn.sendall(b"+OK\r\n")
                elif op == b"DEL":
                    removed = 0
                    with self._lock:
                        for key in cmd[1:]:
                            if key in self.store:
                                del self.store[key]
                                self.ttls.pop(key, None)
                                removed += 1
                    conn.sendall(b":" + str(removed).encode() + b"\r\n")
                elif op in (b"INCR", b"INCRBY"):
                    amount = int(cmd[2].decode()) if len(cmd) >= 3 else 1
                    with self._lock:
                        current = int((self.store.get(cmd[1]) or b"0").decode()) + amount
                        self.store[cmd[1]] = str(current).encode()
                    conn.sendall(b":" + str(current).encode() + b"\r\n")
                elif op == b"EVAL":
                    # EVAL script numkeys key ttl
                    key = cmd[3]
                    ttl = int(cmd[4])
                    with self._lock:
                        current = int((self.store.get(key) or b"0").decode()) + 1
                        self.store[key] = str(current).encode()
                        if current == 1:
                            self.ttls[key] = ttl
                    conn.sendall(b":" + str(current).encode() + b"\r\n")
                else:
                    conn.sendall(b"-ERR unsupported\r\n")
        except OSError:
            pass
        finally:
            conn.close()


def _closed_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_cache_disabled_by_default_is_safe_noop():
    original_url = settings.redis_url
    try:
        settings.redis_url = None
        cache.reset_cache_client()
        assert cache.cache_enabled() is False
        assert cache.redis_health() == "disabled"
        assert cache.get_bytes("az:missing") is None
        assert cache.get_json("az:missing") is None
        assert cache.mget_str(["k1", "k2"]) == [None, None]
        assert cache.set_json("az:k", {"ok": True}, 30) is False
        assert cache.delete_keys("az:k") == 0
        assert cache.incr_with_ttl("az:rl", 60) is None
        assert cache.get_epoch("az:cat:epoch") == "0"
        assert cache.bump_epoch("az:cat:epoch") is None
        assert "redis_url" not in settings.model_dump()
        assert "redis_url" not in repr(settings)
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()


def test_cache_fails_open_without_leaking_credentials(caplog):
    secret = "SuperSecretRedisTokenValue999"
    port = _closed_loopback_port()
    original_url = settings.redis_url
    original_timeout = settings.redis_socket_timeout_seconds
    before_fallbacks = get_runtime_telemetry()["cache_fallbacks"]
    try:
        settings.redis_url = f"redis://:{secret}@127.0.0.1:{port}/0"
        settings.redis_socket_timeout_seconds = 0.15
        cache.reset_cache_client()

        started = time.monotonic()
        with caplog.at_level(logging.WARNING, logger="alphazee.cache"):
            assert cache.cache_enabled() is True
            assert cache.redis_health() == "fallback"
            assert cache.get_json("az:cat:test") is None
            assert cache.set_json("az:cat:test", {"a": 1}, 60) is False
            assert cache.incr_with_ttl("az:rl:test", 60) is None
        elapsed = time.monotonic() - started

        assert elapsed < 3.0
        assert get_runtime_telemetry()["cache_fallbacks"] > before_fallbacks
        assert secret not in caplog.text
    finally:
        settings.redis_url = original_url
        settings.redis_socket_timeout_seconds = original_timeout
        cache.reset_cache_client()


def test_cache_round_trips_and_epochs_against_resp_server():
    server = _MiniRespServer()
    original_url = settings.redis_url
    try:
        settings.redis_url = f"redis://:fixture-secret@127.0.0.1:{server.port}/0"
        cache.reset_cache_client()

        assert cache.redis_health() == "connected"
        assert cache.set_json("az:prod:epoch:1", {"items": [1, 2], "title": "Kurta — Luxury"}, 45) is True
        assert cache.get_json("az:prod:epoch:1") == {"items": [1, 2], "title": "Kurta — Luxury"}
        assert server.ttls[b"az:prod:epoch:1"] == 45

        assert cache.set_bytes("az:raw:1", b"hello", 15) is True
        assert cache.get_bytes("az:raw:1") == b"hello"
        assert cache.mget_str(["az:raw:1", "az:missing"]) == ["hello", None]

        assert cache.get_epoch("az:cat:epoch") == "0"
        assert cache.bump_epoch("az:cat:epoch") == 1
        assert cache.get_epoch("az:cat:epoch") == "1"

        assert cache.incr_with_ttl("az:rl:login:owner", 300) == 1
        assert server.ttls[b"az:rl:login:owner"] == 300
        assert cache.incr_with_ttl("az:rl:login:owner", 300) == 2

        assert cache.delete_keys("az:raw:1", "az:prod:epoch:1") == 2
        assert cache.get_json("az:prod:epoch:1") is None
    finally:
        settings.redis_url = original_url
        cache.reset_cache_client()
        server.close()
