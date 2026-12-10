# services/realtime/tests/test_s5_security.py - Unit tests kiểm tra Origin handshake và kiểm tra lại phiên định kỳ trên WS (S5)
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

REALTIME_ROOT = Path(__file__).resolve().parent.parent
if str(REALTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(REALTIME_ROOT))

if "fastapi" not in sys.modules:
    fastapi_mod = types.ModuleType("fastapi")
    fastapi_mod.WebSocket = object
    fastapi_mod.WebSocketDisconnect = type("WebSocketDisconnect", (Exception,), {})
    fastapi_mod.FastAPI = lambda *args, **kwargs: types.SimpleNamespace(
        get=lambda *a, **kw: (lambda fn: fn),
        websocket=lambda *a, **kw: (lambda fn: fn),
    )
    sys.modules["fastapi"] = fastapi_mod

    responses_mod = types.ModuleType("fastapi.responses")
    responses_mod.JSONResponse = lambda content, status_code=200: types.SimpleNamespace(
        status_code=status_code,
        body=content,
    )
    sys.modules["fastapi.responses"] = responses_mod

if "asyncpg" not in sys.modules:
    asyncpg_mod = types.ModuleType("asyncpg")
    asyncpg_mod.Pool = object
    sys.modules["asyncpg"] = asyncpg_mod

if "confluent_kafka" not in sys.modules:
    kafka_mod = types.ModuleType("confluent_kafka")
    kafka_mod.Consumer = object
    kafka_mod.KafkaError = types.SimpleNamespace(_PARTITION_EOF=0)
    sys.modules["confluent_kafka"] = kafka_mod

from realtime_service import main as rt_main  # noqa: E402


class _FakeWebSocket:
    def __init__(self, headers=None, cookies=None, receive_delay=0.0):
        self.headers = headers if headers is not None else {}
        self.cookies = cookies if cookies is not None else {"sessionid": "valid-session"}
        self.query_params = {}
        self.receive_delay = receive_delay
        self.accepted = False
        self.closed_code = None
        self.sent_texts: list[str] = []

    async def accept(self):
        self.accepted = True

    async def close(self, code: int = 1000):
        self.closed_code = code

    async def send_text(self, text: str):
        self.sent_texts.append(text)

    async def receive_text(self) -> str:
        if self.receive_delay:
            await asyncio.sleep(self.receive_delay)
        raise rt_main.WebSocketDisconnect()


class WsOriginAndSessionRecheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_foreign_origin_with_4003_and_allows_frontend_url(self):
        ws_evil = _FakeWebSocket(
            headers={"origin": "https://evil.example", "host": "playmood.vn", "cookie": "sessionid=abc"},
        )
        ws_ok = _FakeWebSocket(
            headers={"origin": "https://playmood.vn", "host": "playmood.vn", "cookie": "sessionid=abc"},
        )
        ws_missing = _FakeWebSocket(
            headers={"host": "playmood.vn", "cookie": "sessionid=abc"},
        )

        with patch.object(rt_main.config, "FRONTEND_URL", "https://playmood.vn/, http://localhost:8000"), \
             patch.object(rt_main.config, "ALLOWED_WS_ORIGINS", ""), \
             patch.object(rt_main.config, "DEBUG", False), \
             patch.object(rt_main, "get_user_from_session", AsyncMock(return_value={"id": "u1", "username": "alice"})):
            self.assertIsNone(await rt_main._authenticate_ws(ws_evil))
            self.assertEqual(ws_evil.closed_code, 4003)

            self.assertIsNone(await rt_main._authenticate_ws(ws_missing))
            self.assertEqual(ws_missing.closed_code, 4003)

            auth = await rt_main._authenticate_ws(ws_ok)
            self.assertIsNotNone(auth)
            self.assertEqual(auth[0], "abc")
            self.assertEqual(auth[1]["id"], "u1")

    async def test_same_host_fallback_when_no_origin_list_configured(self):
        ws_same = _FakeWebSocket(
            headers={"origin": "http://localhost:8000", "host": "localhost:8000"},
        )
        ws_cross = _FakeWebSocket(
            headers={"origin": "http://attacker.local", "host": "localhost:8000"},
        )
        with patch.object(rt_main.config, "FRONTEND_URL", ""), \
             patch.object(rt_main.config, "ALLOWED_WS_ORIGINS", ""), \
             patch.object(rt_main, "get_user_from_session", AsyncMock(return_value={"id": "u1", "username": "alice"})):
            self.assertIsNotNone(await rt_main._authenticate_ws(ws_same))
            self.assertIsNone(await rt_main._authenticate_ws(ws_cross))
            self.assertEqual(ws_cross.closed_code, 4003)

    async def test_periodic_session_recheck_closes_open_socket_when_session_revoked(self):
        # Socket treo im lặng > interval; lần recheck đầu vẫn hợp lệ, lần hai trả None (session bị thu hồi)
        ws = _FakeWebSocket(
            headers={"origin": "https://playmood.vn", "cookie": "sessionid=revoked-soon"},
            receive_delay=0.35,
        )
        recheck_mock = AsyncMock(
            side_effect=[
                {"id": "u1", "username": "alice"},
                None,
            ]
        )

        received = []
        with patch.object(rt_main, "get_user_from_session", recheck_mock):
            async for msg in rt_main._iter_ws_messages(ws, "revoked-soon", "u1", recheck_interval=0.06):
                received.append(msg)

        self.assertEqual(received, [])
        self.assertEqual(ws.closed_code, 4001)
        self.assertGreaterEqual(recheck_mock.await_count, 2)


if __name__ == "__main__":
    unittest.main()
