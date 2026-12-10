# services/realtime/tests/test_r1_resilience.py - Unit tests kiểm tra reconnect backoff và readiness health check cho R1
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

REALTIME_ROOT = Path(__file__).resolve().parent.parent
if str(REALTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(REALTIME_ROOT))

if "fastapi" not in sys.modules:
    fastapi_mod = types.ModuleType("fastapi")
    fastapi_mod.WebSocket = object
    fastapi_mod.WebSocketDisconnect = Exception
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
from realtime_service import worker as rt_worker  # noqa: E402
from realtime_service.ws_hub import WsHub  # noqa: E402


class _FakePubSub:
    def __init__(self, messages, fail_on_listen=False):
        self._messages = messages
        self._fail_on_listen = fail_on_listen
        self.psubscribe = AsyncMock()
        self.punsubscribe = AsyncMock()
        self.close = AsyncMock()

    async def listen(self):
        if self._fail_on_listen:
            raise ConnectionError("Redis connection dropped")
        for msg in self._messages:
            yield msg


class R1ResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def test_redis_listener_reconnects_with_backoff_and_delivers_after_recovery(self):
        hub = WsHub()
        ws = MagicMock()
        ws.send_text = AsyncMock()
        await hub.add("room1", ws)

        broken_redis = MagicMock()
        broken_redis.ping = AsyncMock()
        broken_redis.pubsub.return_value = _FakePubSub([], fail_on_listen=True)

        recovered_redis = MagicMock()
        recovered_redis.ping = AsyncMock()
        recovered_redis.pubsub.return_value = _FakePubSub([
            {
                "type": "pmessage",
                "channel": "room:room1",
                "data": json.dumps({"type": "ping_ok"}),
            }
        ])

        hub._redis = broken_redis
        sleep_delays = []

        async def fake_sleep(delay):
            sleep_delays.append(delay)

        async def fake_setup():
            hub._redis = recovered_redis

        with patch.object(hub, "setup", side_effect=fake_setup), patch(
            "realtime_service.ws_hub.asyncio.sleep", side_effect=fake_sleep
        ):
            await hub.start_redis_listener(base_delay=0.5, max_delay=4.0, max_attempts=2)

        self.assertEqual(sleep_delays, [0.5])
        ws.send_text.assert_awaited_once()
        self.assertEqual(json.loads(ws.send_text.call_args[0][0]), {"type": "ping_ok"})
        self.assertFalse(hub.listener_running)

    async def test_redis_listener_exponential_backoff_caps_at_max_delay(self):
        hub = WsHub()
        hub._redis = None
        sleep_delays = []

        async def fake_sleep(delay):
            sleep_delays.append(delay)

        with patch.object(hub, "setup", new=AsyncMock()), patch(
            "realtime_service.ws_hub.asyncio.sleep", side_effect=fake_sleep
        ):
            await hub.start_redis_listener(base_delay=1.0, max_delay=2.5, max_attempts=4)

        self.assertEqual(sleep_delays, [1.0, 2.0, 2.5])

    async def test_kafka_worker_retries_on_failure_and_processes_messages(self):
        hub = WsHub()
        hub.publish = AsyncMock()
        status = {"running": False, "last_error": None}
        sleep_delays = []

        class _FakeMsg:
            def error(self):
                return None

            def topic(self):
                return "playmood.user.followed"

            def value(self):
                return json.dumps({"follower_id": "u1", "following_id": "u2"}).encode("utf-8")

        poll_calls = 0

        class _FakeConsumer:
            def subscribe(self, _topics):
                return None

            def poll(self, _timeout):
                nonlocal poll_calls
                poll_calls += 1
                if poll_calls == 1:
                    return _FakeMsg()
                raise RuntimeError("Transient Kafka poll error")

            def close(self):
                return None

        build_attempts = 0

        def fake_build_consumer():
            nonlocal build_attempts
            build_attempts += 1
            if build_attempts == 1:
                raise RuntimeError("Broker unavailable")
            return _FakeConsumer()

        async def fake_sleep(delay):
            sleep_delays.append(delay)

        with patch.object(rt_worker.config, "KAFKA_ENABLED", True), patch.object(
            rt_worker, "_build_consumer", side_effect=fake_build_consumer
        ), patch("realtime_service.worker.asyncio.sleep", side_effect=fake_sleep):
            await rt_worker.run_kafka_worker(
                hub,
                pool=None,
                status=status,
                base_delay=0.2,
                max_delay=1.0,
                max_attempts=2,
            )

        self.assertEqual(build_attempts, 2)
        self.assertEqual(sleep_delays, [0.2])
        hub.publish.assert_awaited_once()
        self.assertFalse(status["running"])
        self.assertIn("Transient Kafka poll error", status["last_error"])

    async def test_readiness_health_requires_live_listener_and_kafka_worker(self):
        fake_redis = MagicMock()
        fake_redis.ping = AsyncMock()
        fake_task = MagicMock()
        fake_task.done.return_value = False
        fake_json_resp = lambda content, status_code=200: types.SimpleNamespace(
            status_code=status_code,
            body=content,
        )

        with patch.object(rt_main, "JSONResponse", side_effect=fake_json_resp), patch.object(
            rt_main, "db_pool", object()
        ), patch.object(
            rt_main.hub, "_redis", fake_redis
        ), patch.object(rt_main.hub, "listener_running", False), patch.object(
            rt_main, "redis_listener_task", fake_task
        ), patch.object(rt_main.config, "KAFKA_ENABLED", False):
            # Redis ping OK nhưng listener đã chết -> phải trả 503
            res_down = await rt_main.health(type="readiness")
            self.assertEqual(res_down.status_code, 503)

            # Liveness vẫn 200
            res_live = await rt_main.health(type="liveness")
            self.assertEqual(res_live.status_code, 200)

        # Khi listener sống và Kafka bật nhưng worker chưa running -> 503
        with patch.object(rt_main, "JSONResponse", side_effect=fake_json_resp), patch.object(
            rt_main, "db_pool", object()
        ), patch.object(
            rt_main.hub, "_redis", fake_redis
        ), patch.object(rt_main.hub, "listener_running", True), patch.object(
            rt_main, "redis_listener_task", fake_task
        ), patch.object(rt_main, "kafka_worker_task", fake_task), patch.object(
            rt_main, "kafka_worker_status", {"running": False, "last_error": None}
        ), patch.object(rt_main.config, "KAFKA_ENABLED", True):
            res_kafka_down = await rt_main.health(type="readiness")
            self.assertEqual(res_kafka_down.status_code, 503)

        # Tất cả khỏe mạnh -> 200
        with patch.object(rt_main, "JSONResponse", side_effect=fake_json_resp), patch.object(
            rt_main, "db_pool", object()
        ), patch.object(
            rt_main.hub, "_redis", fake_redis
        ), patch.object(rt_main.hub, "listener_running", True), patch.object(
            rt_main, "redis_listener_task", fake_task
        ), patch.object(rt_main, "kafka_worker_task", fake_task), patch.object(
            rt_main, "kafka_worker_status", {"running": True, "last_error": None}
        ), patch.object(rt_main.config, "KAFKA_ENABLED", True):
            res_ok = await rt_main.health(type="readiness")
            self.assertEqual(res_ok.status_code, 200)

    async def test_song_published_fans_out_to_all_followers_in_batches(self):
        hub = MagicMock()
        hub.publish = AsyncMock()
        follower_rows = [{"follower_id": f"f-{i}"} for i in range(75)]

        fake_conn = MagicMock()
        fake_conn.fetchrow = AsyncMock(return_value={"username": "ArtistA"})
        fake_conn.fetch = AsyncMock(return_value=follower_rows)
        fake_pool = MagicMock()
        fake_pool.acquire.return_value.__aenter__ = AsyncMock(return_value=fake_conn)
        fake_pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)

        await rt_worker._handle_song_published(
            {"artist_id": "a1", "song_id": "s1", "title": "Track 1"},
            hub,
            fake_pool,
        )
        self.assertEqual(hub.publish.await_count, 75)

    def test_build_kafka_client_config_supports_sasl_and_plaintext(self):
        with patch.object(rt_main.config, "KAFKA_SECURITY_PROTOCOL", ""), patch.object(
            rt_main.config, "KAFKA_SASL_USERNAME", ""
        ), patch.object(rt_main.config, "KAFKA_SASL_PASSWORD", ""), patch.object(
            rt_main.config, "KAFKA_SSL_CA_LOCATION", ""
        ):
            plain = rt_main.config.build_kafka_client_config()
            self.assertNotIn("security.protocol", plain)

        with patch.object(rt_main.config, "KAFKA_SECURITY_PROTOCOL", ""), patch.object(
            rt_main.config, "KAFKA_SASL_MECHANISM", "PLAIN"
        ), patch.object(rt_main.config, "KAFKA_SASL_USERNAME", "rt_user"), patch.object(
            rt_main.config, "KAFKA_SASL_PASSWORD", "rt_pass"
        ), patch.object(rt_main.config, "KAFKA_SSL_CA_LOCATION", ""):
            sasl = rt_main.config.build_kafka_client_config()
            self.assertEqual(sasl["security.protocol"], "SASL_PLAINTEXT")
            self.assertEqual(sasl["sasl.username"], "rt_user")
            self.assertEqual(sasl["sasl.password"], "rt_pass")


if __name__ == "__main__":
    unittest.main()
