"""MCP über SSE mit dem offiziellen MCP-SDK (``mcp.client.sse.sse_client``).

Live-Befund 2026-11-30: Der Server meldete im SSE-``endpoint``-Ereignis
``/mcp/mcp/messages/?session_id=…`` — das MCP-SDK (1.30) hängt den
Mount-Präfix ``/mcp`` (ASGI ``root_path``) selbst vor den konfigurierten
Pfad. Jeder Standard-Client (Claude Desktop, ChatGPT, MCP-SDK) POSTete
damit ins Leere (404). Dieser Test startet einen echten HTTP-Server
(uvicorn) mit der MCP-App wie in ``main.py`` unter ``/mcp`` und verbindet
sich mit dem offiziellen SDK-Client: initialize + tools/list müssen
durchgehen. Nur die Token-Prüfung gegen die DB wird ersetzt.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
import uuid
from types import SimpleNamespace

import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from starlette.applications import Starlette
from starlette.routing import Mount

import app.mcp.transport as transport


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def mcp_server(monkeypatch):
    user = SimpleNamespace(id=uuid.uuid4())
    key = SimpleNamespace(id=uuid.uuid4())

    async def fake_auth(scope):
        headers = dict(scope.get("headers") or [])
        if headers.get(b"authorization") == b"Bearer pat_test":
            return transport.Principal(user=user, api_key=key)
        return None

    monkeypatch.setattr(transport, "_authenticate_scope", fake_auth)
    app = Starlette(routes=[Mount("/mcp", app=transport.build_mcp_app())])
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_official_sdk_client_can_initialize_and_list_tools(mcp_server):
    async def run():
        async with sse_client(
            f"{mcp_server}/mcp/sse",
            headers={"Authorization": "Bearer pat_test"},
            timeout=5,
            sse_read_timeout=10,
        ) as (read, write):
            async with ClientSession(read, write) as session:
                init = await asyncio.wait_for(session.initialize(), 10)
                tools = await asyncio.wait_for(session.list_tools(), 10)
                return init, tools

    init, tools = asyncio.run(run())
    assert init.serverInfo.name == "baulv-mcp"
    assert len(tools.tools) == 15


def test_advertised_messages_path_is_not_doubled(mcp_server):
    """Das ``endpoint``-Ereignis muss auf /mcp/messages/ zeigen."""
    import httpx

    with httpx.Client(timeout=5) as client:
        with client.stream(
            "GET", f"{mcp_server}/mcp/sse",
            headers={"Authorization": "Bearer pat_test", "Accept": "text/event-stream"},
        ) as r:
            assert r.status_code == 200
            data = None
            for line in r.iter_lines():
                if line.startswith("data:"):
                    data = line[5:].strip()
                    break
    assert data is not None
    assert data.startswith("/mcp/messages/?session_id=")
