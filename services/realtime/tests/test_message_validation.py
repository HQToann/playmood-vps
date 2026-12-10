# services/realtime/tests/test_message_validation.py - Unit tests kiểm tra chống XSS qua image_url và giới hạn độ dài content (S1)
import sys
import types
import unittest
from pathlib import Path

REALTIME_ROOT = Path(__file__).resolve().parent.parent
if str(REALTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(REALTIME_ROOT))

# Stub tối thiểu cho môi trường host không cài đủ dependency runtime của container realtime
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
    responses_mod.JSONResponse = lambda *a, **kw: None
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

from unittest.mock import AsyncMock, MagicMock, patch

from realtime_service import main as rt_main  # noqa: E402
from realtime_service.main import _sanitize_chat_message_input, _validate_chat_image_url  # noqa: E402


class RealtimeMessageValidationTests(unittest.TestCase):
    def test_accepts_valid_cloudinary_https_image_url(self):
        url = "https://res.cloudinary.com/playmood/image/upload/v1/chat_images/img.png"
        self.assertEqual(_validate_chat_image_url(url), url)

    def test_rejects_malicious_and_non_cloudinary_urls(self):
        bad_urls = [
            "javascript:alert(1)",
            'x" onerror="alert(1)',
            "http://res.cloudinary.com/playmood/image/upload/img.png",
            "https://evil.example.com/img.png",
            "https://res.cloudinary.com:8443/img.png",
            "https://user@res.cloudinary.com/img.png",
            "data:image/svg+xml,<svg onload=alert(1)>",
        ]
        for bad in bad_urls:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    _validate_chat_image_url(bad)

    def test_rejects_oversized_or_empty_message(self):
        with self.assertRaises(ValueError):
            _sanitize_chat_message_input({"content": "a" * 2001})
        with self.assertRaises(ValueError):
            _sanitize_chat_message_input({"content": "   ", "image_url": ""})

    def test_accepts_valid_content_and_strips_whitespace(self):
        content, img, shared = _sanitize_chat_message_input({
            "content": "  Xin chào PlayMood  ",
            "image_url": "https://res.cloudinary.com/demo/image/upload/test.jpg",
        })
        self.assertEqual(content, "Xin chào PlayMood")
        self.assertEqual(img, "https://res.cloudinary.com/demo/image/upload/test.jpg")
        self.assertIsNone(shared["shared_song_id"])

    def test_accepts_shared_song_only_without_text_and_rejects_bad_uuid(self):
        song_uuid = "11111111-1111-4111-8111-111111111111"
        content, img, shared = _sanitize_chat_message_input({
            "content": "",
            "shared_song_id": song_uuid,
        })
        self.assertEqual(content, "")
        self.assertIsNone(img)
        self.assertEqual(shared["shared_song_id"], song_uuid)

        with self.assertRaises(ValueError):
            _sanitize_chat_message_input({"shared_song_id": "not-a-uuid"})


class RealtimeSharedAttachmentCreateTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_message_saves_and_returns_shared_song(self):
        song_uuid = "11111111-1111-4111-8111-111111111111"
        conv_uuid = "22222222-2222-4222-8222-222222222222"
        user = {"id": "33333333-3333-4333-8333-333333333333", "username": "alice"}

        fake_conn = MagicMock()
        fake_tx = MagicMock()
        fake_tx.__aenter__ = AsyncMock(return_value=None)
        fake_tx.__aexit__ = AsyncMock(return_value=None)
        fake_conn.transaction.return_value = fake_tx
        fake_conn.fetchrow = AsyncMock(side_effect=[
            {"id": song_uuid, "title": "Bài hát hay", "cover_image": "music_platform/covers/songs/abc"},
            {"id": "44444444-4444-4444-8444-444444444444", "content": "", "image_url": None, "created_at": "2026-12-10T10:00:00Z"},
        ])
        fake_conn.execute = AsyncMock()

        fake_acquire = MagicMock()
        fake_acquire.__aenter__ = AsyncMock(return_value=fake_conn)
        fake_acquire.__aexit__ = AsyncMock(return_value=None)
        fake_pool = MagicMock()
        fake_pool.acquire.return_value = fake_acquire

        with patch.object(rt_main, "db_pool", fake_pool), patch.dict(
            "os.environ", {"CLOUDINARY_URL": "cloudinary://k:s@demo_cloud"}, clear=False
        ):
            msg = await rt_main._create_message(user, conv_uuid, {"content": "", "shared_song_id": song_uuid})

        self.assertIsNotNone(msg)
        self.assertEqual(msg["shared_song"]["id"], song_uuid)
        self.assertEqual(msg["shared_song"]["title"], "Bài hát hay")
        self.assertEqual(
            msg["shared_song"]["cover_image"],
            "https://res.cloudinary.com/demo_cloud/image/upload/f_auto,q_auto/music_platform/covers/songs/abc",
        )
        insert_sql = fake_conn.fetchrow.await_args_list[1][0][0]
        self.assertIn("shared_song_id", insert_sql)
        self.assertEqual(fake_conn.fetchrow.await_args_list[1][0][6], song_uuid)

    async def test_create_message_rejects_nonexistent_shared_song(self):
        song_uuid = "11111111-1111-4111-8111-111111111111"
        conv_uuid = "22222222-2222-4222-8222-222222222222"
        user = {"id": "33333333-3333-4333-8333-333333333333", "username": "alice"}

        fake_conn = MagicMock()
        fake_tx = MagicMock()
        fake_tx.__aenter__ = AsyncMock(return_value=None)
        fake_tx.__aexit__ = AsyncMock(return_value=None)
        fake_conn.transaction.return_value = fake_tx
        fake_conn.fetchrow = AsyncMock(return_value=None)

        fake_acquire = MagicMock()
        fake_acquire.__aenter__ = AsyncMock(return_value=fake_conn)
        fake_acquire.__aexit__ = AsyncMock(return_value=None)
        fake_pool = MagicMock()
        fake_pool.acquire.return_value = fake_acquire

        with patch.object(rt_main, "db_pool", fake_pool):
            with self.assertRaises(ValueError):
                await rt_main._create_message(user, conv_uuid, {"shared_song_id": song_uuid})


if __name__ == "__main__":
    unittest.main()
