"""Tests for SupervisorHandler error handling of the Supervisor API.

Supervisor raises APINotFound("Backup does not exist") with HTTP 404 for unknown
backup slugs (see supervisor/api/backups.py `_extract_slug`), so that message
must survive to `AutoBackup._purge_snapshot` for expired-tracking cleanup.
"""

import asyncio

import aiohttp
import pytest

from custom_components.auto_backup.handlers import HassioAPIError, SupervisorHandler


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body
        self.content = FakeContent()

    async def json(self):
        return self._body


class FakeContent:
    async def read(self, size):
        return b""


class FakeSession:
    def __init__(self, status=200, body=None):
        self._response = FakeResponse(status, body or {"result": "ok", "data": {}})
        self.request_args = None
        self.closed = False

    async def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)
        return self._response

    async def close(self):
        self.closed = True


def make_handler(status, body):
    session = FakeSession(status, body)
    return SupervisorHandler("supervisor", session)


def test_remove_backup_success():
    handler = make_handler(200, {"result": "ok", "data": {}})
    assert asyncio.run(handler.remove_backup("slug")) == {}


def test_remove_backup_missing_backup_surfaces_api_message():
    handler = make_handler(404, {"result": "error", "message": "Backup does not exist"})
    with pytest.raises(HassioAPIError, match="^Backup does not exist$"):
        asyncio.run(handler.remove_backup("slug"))


def test_remove_backup_surfaces_error_message_from_400():
    handler = make_handler(400, {"result": "error", "message": "boom"})
    with pytest.raises(HassioAPIError, match="boom"):
        asyncio.run(handler.remove_backup("slug"))


def test_supervisor_handler_uses_tcp_token_when_socket_is_unavailable(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "test-token")
    session = FakeSession()
    handler = SupervisorHandler("supervisor", session)

    asyncio.run(handler.send_command("/addons", method="get"))

    args, kwargs = session.request_args
    assert args[:2] == ("get", "http://supervisor/addons")
    assert kwargs["headers"] == {"Authorization": "Bearer test-token"}
    assert handler._session is session


def test_supervisor_handler_uses_unix_socket_when_available(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERVISOR_SOCKET", "/run/supervisor.sock")
    shared_session = FakeSession()
    socket_session = FakeSession()
    connector = object()
    constructor_args = {}
    connector_args = {}

    def create_connector(**kwargs):
        connector_args.update(kwargs)
        return connector

    monkeypatch.setattr(aiohttp, "UnixConnector", create_connector)

    def create_session(**kwargs):
        constructor_args.update(kwargs)
        return socket_session

    monkeypatch.setattr(aiohttp, "ClientSession", create_session)
    handler = SupervisorHandler("supervisor", shared_session)

    asyncio.run(handler.send_command("/addons", method="get"))

    args, kwargs = socket_session.request_args
    assert args[:2] == ("get", "http://supervisor/addons")
    assert kwargs["headers"] == {}

    asyncio.run(handler.download_backup("slug", str(tmp_path / "backup.tar")))

    args, kwargs = socket_session.request_args
    assert args[:2] == ("get", "http://supervisor/backups/slug/download")
    assert kwargs["headers"] == {}
    assert connector_args == {"path": "/run/supervisor.sock"}
    assert constructor_args["connector"] is connector
    assert isinstance(constructor_args["cookie_jar"], aiohttp.DummyCookieJar)
    asyncio.run(handler.async_close())
    assert socket_session.closed
    assert not shared_session.closed


def test_tcp_fallback_does_not_close_shared_session(monkeypatch):
    monkeypatch.delenv("SUPERVISOR_SOCKET", raising=False)
    session = FakeSession()
    handler = SupervisorHandler("supervisor", session)

    asyncio.run(handler.async_close())

    assert not session.closed
