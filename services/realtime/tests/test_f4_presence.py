# services/realtime/tests/test_f4_presence.py - Unit tests kiểm tra multi-tab presence và heartbeat trên ws_global (F4)
import json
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
from realtime_service.ws_hub import WsHub  # noqa: E402


class _FakeRedisPresence:
    def __init__(self):
        self.sets: dict[str, set[str]] = {}
        self.ttls: dict[str, int] = {}
        self.published: list[tuple[str, str]] = []

    async def sadd(self, key: str, value: str) -> int:
        s = self.sets.setdefault(key, set())
        before = len(s)
        s.add(value)
        return len(s) - before

    async def srem(self, key: str, value: str) -> int:
        s = self.sets.get(key)
        if not s or value not in s:
            return 0
        s.remove(value)
        return 1

    async def scard(self, key: str) -> int:
        return len(self.sets.get(key, set()))

    async def expire(self, key: str, seconds: int) -> bool:
        self.ttls[key] = seconds
        return True

    async def publish(self, channel: str, payload: str) -> int:
        self.published.append((channel, payload))
        return 1


class _FakeWebSocket:
    def __init__(self, incoming_texts=None, cookies=None):
        self.cookies = cookies or {"sessionid": "valid-session"}
        self.headers = {}
        self.query_params = {}
        self._incoming = list(incoming_texts or [])
        self.sent_texts: list[str] = []
        self.accepted = False
        self.closed_code: int | None = None

    async def accept(self):
        self.accepted = True

    async def close(self, code: int = 1000):
        self.closed_code = code

    async def send_text(self, text: str):
        self.sent_texts.append(text)

    async def receive_text(self) -> str:
        if self._incoming:
            return self._incoming.pop(0)
        raise rt_main.WebSocketDisconnect()


class MultiTabPresenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_wshub_multi_tab_presence_counts_and_ttl(self):
        hub = WsHub()
        fake_redis = _FakeRedisPresence()
        hub._redis = fake_redis

        conn1, became_online_1 = await hub.register_presence("u1")
        self.assertTrue(became_online_1)
        self.assertEqual(fake_redis.ttls["presence:conns:u1"], WsHub.PRESENCE_TTL_SECONDS)

        conn2, became_online_2 = await hub.register_presence("u1")
        self.assertFalse(became_online_2)

        online = await hub.get_online_user_ids(["u1", "u2"])
        self.assertEqual(online, ["u1"])

        fake_redis.ttls["presence:conns:u1"] = 5
        await hub.refresh_presence("u1", conn1)
        self.assertEqual(fake_redis.ttls["presence:conns:u1"], WsHub.PRESENCE_TTL_SECONDS)

        became_offline_1 = await hub.unregister_presence("u1", conn1)
        self.assertFalse(became_offline_1)
        self.assertEqual(await hub.get_online_user_ids(["u1"]), ["u1"])

        became_offline_2 = await hub.unregister_presence("u1", conn2)
        self.assertTrue(became_offline_2)
        self.assertEqual(await hub.get_online_user_ids(["u1"]), [])

    async def test_wshub_presence_local_fallback_without_redis(self):
        hub = WsHub()
        hub._redis = None

        c1, on1 = await hub.register_presence("u1")
        c2, on2 = await hub.register_presence("u1")
        self.assertTrue(on1)
        self.assertFalse(on2)
        self.assertEqual(await hub.get_online_user_ids(["u1", "u2"]), ["u1"])

        self.assertFalse(await hub.unregister_presence("u1", c1))
        self.assertEqual(await hub.get_online_user_ids(["u1"]), ["u1"])
        self.assertTrue(await hub.unregister_presence("u1", c2))
        self.assertEqual(await hub.get_online_user_ids(["u1"]), [])

    async def test_ws_global_unauthenticated_closes_4001(self):
        ws = _FakeWebSocket(cookies={})
        with patch.object(rt_main.config, "ALLOWED_WS_ORIGINS", ""), \
             patch.object(rt_main.config, "FRONTEND_URL", ""), \
             patch.object(rt_main, "get_user_from_session", AsyncMock(return_value=None)):
            await rt_main.ws_global(ws)
        self.assertEqual(ws.closed_code, 4001)
        self.assertFalse(ws.accepted)

    async def test_ws_global_multi_tab_emits_single_online_and_offline(self):
        hub = WsHub()
        fake_redis = _FakeRedisPresence()
        hub._redis = fake_redis

        # Giả lập bạn bè f1 đang online trước khi u1 vào
        await hub.register_presence("f1")

        # Giữ tab 1 mở trong khi tab 2 mở rồi đóng bằng hook queue
        ws_tab1 = _FakeWebSocket()
        ws_tab2 = _FakeWebSocket(incoming_texts=[json.dumps({"type": "heartbeat"})])

        published_events: list[tuple[str, dict]] = []
        original_publish = hub.publish

        async def record_publish(room: str, payload: dict):
            published_events.append((room, payload))
            await original_publish(room, payload)

        with patch.object(rt_main.config, "ALLOWED_WS_ORIGINS", ""), \
             patch.object(rt_main.config, "FRONTEND_URL", ""), \
             patch.object(rt_main, "hub", hub), \
             patch.object(hub, "publish", side_effect=record_publish), \
             patch.object(rt_main, "get_user_from_session", AsyncMock(return_value={"id": "u1", "username": "alice"})), \
             patch.object(rt_main, "_get_friend_ids", AsyncMock(return_value=["f1", "f2"])):

            # Mở tab 1 và giữ conn1 bằng register_presence giả lập 2 tab đồng thời:
            # Đầu tiên chạy tab 2 khi tab 1 chưa đóng (cùng lúc đã có 1 kết nối active)
            # Thực thi ws_global tuần tự cho 2 trường hợp rõ ràng:
            # 1) Tab 1 (duy nhất) mở + heartbeat + đóng -> 1 online + snapshot([f1]) + heartbeat_ack + 1 offline
            ws_single = _FakeWebSocket(incoming_texts=[json.dumps({"type": "heartbeat"})])
            await rt_main.ws_global(ws_single)

            sent_single = [json.loads(t) for t in ws_single.sent_texts]
            self.assertEqual(sent_single[0], {"type": "presence_snapshot", "online_user_ids": ["f1"]})
            self.assertEqual(sent_single[1], {"type": "heartbeat_ack"})

            online_events = [e for e in published_events if e[1].get("status") == "online"]
            offline_events = [e for e in published_events if e[1].get("status") == "offline"]
            self.assertEqual(len(online_events), 2)   # 1 event/bạn (f1, f2)
            self.assertEqual(len(offline_events), 2)  # 1 event/bạn (f1, f2)

            # 2) Khi user đã có sẵn 1 kết nối khác đang mở -> mở/đóng tab 2 không phát online/offline trùng
            published_events.clear()
            existing_conn, _ = await hub.register_presence("u1")
            try:
                await rt_main.ws_global(ws_tab2)
                self.assertEqual(published_events, [])
                sent_tab2 = [json.loads(t) for t in ws_tab2.sent_texts]
                self.assertEqual(sent_tab2[0], {"type": "presence_snapshot", "online_user_ids": ["f1"]})
                self.assertEqual(sent_tab2[1], {"type": "heartbeat_ack"})
            finally:
                became_offline_last = await hub.unregister_presence("u1", existing_conn)
                self.assertTrue(became_offline_last)


if __name__ == "__main__":
    unittest.main()
