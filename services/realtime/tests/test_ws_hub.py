# services/realtime/tests/test_ws_hub.py - Unit tests kiểm tra loại trùng tin nhắn liên Pod (F2) cho WsHub
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Đảm bảo import được realtime_service khi chạy từ gốc repo hoặc từ services/realtime
REALTIME_ROOT = Path(__file__).resolve().parent.parent
if str(REALTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(REALTIME_ROOT))

# Fallback tối thiểu nếu môi trường test không cài sẵn fastapi
if "fastapi" not in sys.modules:
    fastapi_stub = types.ModuleType("fastapi")
    fastapi_stub.WebSocket = object
    sys.modules["fastapi"] = fastapi_stub

from realtime_service.ws_hub import WsHub  # noqa: E402


class _FakePubSub:
    def __init__(self, messages):
        self._messages = messages
        self.psubscribe = AsyncMock()
        self.punsubscribe = AsyncMock()
        self.close = AsyncMock()

    async def listen(self):
        for msg in self._messages:
            yield msg


class WsHubDeduplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_publish_attaches_origin_to_redis_without_leaking_to_local_clients(self):
        hub = WsHub()
        ws = MagicMock()
        ws.send_text = AsyncMock()
        await hub.add("chat_1", ws)

        fake_redis = MagicMock()
        fake_redis.publish = AsyncMock()
        hub._redis = fake_redis

        payload = {"type": "new_message", "data": {"id": "m1", "content": "hi"}}
        await hub.publish("chat_1", payload)

        # Client nội bộ nhận đúng 1 lần và không chứa _origin
        ws.send_text.assert_awaited_once()
        sent_local = json.loads(ws.send_text.call_args[0][0])
        self.assertEqual(sent_local, payload)
        self.assertNotIn("_origin", payload)

        # Gói gửi lên Redis có gắn _origin của Pod
        fake_redis.publish.assert_awaited_once()
        channel, raw_redis = fake_redis.publish.call_args[0]
        self.assertEqual(channel, "room:chat_1")
        sent_redis = json.loads(raw_redis)
        self.assertEqual(sent_redis["_origin"], hub.origin_id)
        self.assertEqual(sent_redis["data"], payload["data"])

    async def test_listener_skips_own_origin_and_forwards_other_pods_and_web_events(self):
        hub = WsHub()
        ws = MagicMock()
        ws.send_text = AsyncMock()
        await hub.add("chat_1", ws)

        messages = [
            # 1. Echo từ chính Pod này -> phải bỏ qua
            {
                "type": "pmessage",
                "channel": "room:chat_1",
                "data": json.dumps({"type": "new_message", "data": {"id": "self"}, "_origin": hub.origin_id}),
            },
            # 2. Từ Pod khác -> phải phát và xóa _origin
            {
                "type": "pmessage",
                "channel": "room:chat_1",
                "data": json.dumps({"type": "new_message", "data": {"id": "other-pod"}, "_origin": "other-pod-uuid"}),
            },
            # 3. Từ Web (không có _origin) -> phải phát
            {
                "type": "pmessage",
                "channel": "room:chat_1",
                "data": json.dumps({"type": "new_message", "data": {"id": "from-web"}}),
            },
        ]

        fake_pubsub = _FakePubSub(messages)
        fake_redis = MagicMock()
        fake_redis.ping = AsyncMock()
        fake_redis.pubsub.return_value = fake_pubsub
        hub._redis = fake_redis

        await hub.start_redis_listener(max_attempts=1)

        self.assertEqual(ws.send_text.await_count, 2)
        delivered = [json.loads(c[0][0]) for c in ws.send_text.await_args_list]
        self.assertEqual([d["data"]["id"] for d in delivered], ["other-pod", "from-web"])
        for item in delivered:
            self.assertNotIn("_origin", item)

    async def test_redis_url_password_is_masked_in_logs(self):
        from realtime_service import ws_hub as ws_hub_mod

        secret_url = "redis://:super_secret_pw@192.168.1.30:6379/0"
        masked = ws_hub_mod._mask_redis_url(secret_url)
        self.assertNotIn("super_secret_pw", masked)
        self.assertIn("***@192.168.1.30:6379", masked)

        hub = WsHub()
        with patch.object(ws_hub_mod.config, "REDIS_URL", secret_url), \
             patch.object(ws_hub_mod.aioredis, "from_url", side_effect=ConnectionError(f"failed {secret_url}")), \
             self.assertLogs(ws_hub_mod.logger.name, level="ERROR") as captured:
            await hub.setup()

        joined_logs = "\n".join(captured.output)
        self.assertNotIn("super_secret_pw", joined_logs)
        self.assertIn("***", joined_logs)


if __name__ == "__main__":
    unittest.main()
