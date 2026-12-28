"""The cache client verifies a TLS Redis: its certificate chain and its host name."""

import asyncio
import ssl
import subprocess
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError

from epguides_api.core import cache
from epguides_api.core.config import Settings


def _openssl(*args: str, cwd: Path) -> None:
    subprocess.run(["openssl", *args], cwd=cwd, check=True, capture_output=True)


def _issue(directory: Path, name: str) -> None:
    _openssl(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=test-ca"),
        *("-addext", "keyUsage=critical,keyCertSign,cRLSign"),
        *("-keyout", "ca.key", "-out", "ca.crt"),
        cwd=directory,
    )
    _openssl(
        *("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", f"/CN={name}"),
        *("-CA", "ca.crt", "-CAkey", "ca.key", "-addext", f"subjectAltName=DNS:{name}"),
        *("-addext", "basicConstraints=CA:FALSE", "-keyout", "tls.key", "-out", "tls.crt"),
        cwd=directory,
    )


async def _answer_as_redis(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, credentials: tuple[bytes, bytes] | None
) -> None:
    authenticated = credentials is None
    while header := await reader.readline():
        words = []
        for _ in range(int(header[1:])):
            length = int((await reader.readline())[1:])
            words.append(await reader.readexactly(length))
            await reader.readexactly(2)
        command, *args = words
        reply = b"+OK\r\n"
        if command.upper() == b"HELLO":
            reply = b"%1\r\n+proto\r\n:3\r\n"
            if args[1:2] == [b"AUTH"]:
                authenticated = tuple(args[2:]) == credentials
        elif command.upper() == b"AUTH":
            if len(args) == 1:
                args.insert(0, b"default")
            authenticated = tuple(args) == credentials
        elif command.upper() == b"PING":
            reply = b"+PONG\r\n" if authenticated else b"-NOAUTH Authentication required\r\n"
        writer.write(reply)
        await writer.drain()
    writer.close()


async def _ping(
    directory: Path, host: str, ca_file: Path | None, *, credentials: tuple[bytes, bytes] | None = None
) -> bool:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(directory / "tls.crt", directory / "tls.key")
    handler = partial(_answer_as_redis, credentials=credentials)
    server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    with (
        patch.object(cache, "_redis_client", None),
        patch.object(cache, "_redis_pool", None),
        patch.object(cache.settings, "REDIS_HOST", host),
        patch.object(cache.settings, "REDIS_PORT", port),
        patch.object(cache.settings, "REDIS_TLS", True),
        patch.object(cache.settings, "REDIS_TLS_CA_FILE", ca_file),
    ):
        client = await cache.get_redis()
        try:
            return await client.ping()
        finally:
            await cache.close_redis_pool()
            server.close()


@pytest.mark.asyncio
async def test_connects_over_tls_when_the_certificate_names_the_host(tmp_path: Path):
    _issue(tmp_path, "localhost")

    assert await _ping(tmp_path, "localhost", tmp_path / "ca.crt") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("username", ["cache-reader", "", None])
async def test_authenticates_over_verified_tls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, username: str | None):
    _issue(tmp_path, "localhost")
    monkeypatch.setenv("REDIS_PASSWORD", "fixture-password")
    if username is None:
        monkeypatch.delenv("REDIS_USERNAME", raising=False)
    else:
        monkeypatch.setenv("REDIS_USERNAME", username)
    credentials = ((username or "default").encode(), b"fixture-password")

    with patch.object(cache, "settings", Settings(_env_file=None)):
        assert await _ping(tmp_path, "localhost", tmp_path / "ca.crt", credentials=credentials)


@pytest.mark.asyncio
async def test_refuses_a_certificate_for_another_host_name(tmp_path: Path):
    _issue(tmp_path, "another-host")

    with pytest.raises(RedisConnectionError, match="(?i)hostname mismatch"):
        await _ping(tmp_path, "localhost", tmp_path / "ca.crt")


@pytest.mark.asyncio
async def test_verifies_against_the_system_cas_when_no_ca_file_is_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _issue(tmp_path, "localhost")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "ca.crt"))

    assert await _ping(tmp_path, "localhost", None) is True


@pytest.mark.asyncio
async def test_refuses_a_certificate_the_system_cas_did_not_sign(tmp_path: Path):
    _issue(tmp_path, "localhost")

    with pytest.raises(RedisConnectionError, match="CERTIFICATE_VERIFY_FAILED"):
        await _ping(tmp_path, "localhost", None)


def test_without_tls_settings_the_connection_is_plain():
    with patch.object(cache.settings, "REDIS_TLS", False), patch.object(cache.settings, "REDIS_TLS_CA_FILE", None):
        assert cache._redis_tls_options() == {}


def test_missing_ca_file_fails_at_startup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("REDIS_TLS_CA_FILE", str(tmp_path / "absent.crt"))

    with pytest.raises(ValidationError, match="REDIS_TLS_CA_FILE"):
        Settings()
