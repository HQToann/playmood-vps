# music_platform/recsys_cache_sync.py - Đọc danh sách bài hát gợi ý (recsys:for_you:<user_id>) từ Redis do VM2 ghi
import json
import logging
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)
_redis_client = None
_redis_url_cached = None


def _get_redis_client():
    """Tạo Redis client đọc trực tiếp JSON thuần do VM2 (Recommender) ghi."""
    global _redis_client, _redis_url_cached
    redis_url = getattr(settings, "REDIS_URL", None)
    if not redis_url:
        return None
    if _redis_client is None or _redis_url_cached != redis_url:
        import redis
        _redis_client = redis.from_url(
            redis_url,
            decode_responses=True,
            socket_timeout=0.5,
            socket_connect_timeout=0.5,
        )
        _redis_url_cached = redis_url
    return _redis_client


def _parse_song_ids(data) -> list[str] | None:
    if not data:
        return None
    if isinstance(data, str):
        parsed = json.loads(data)
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        return None
    if isinstance(data, list):
        return [str(item) for item in data]
    return None


def get_cached_recommendations(user_id) -> list[str] | None:
    """
    Lấy danh sách song_id đã được VM2 (Recommender) tính toán và lưu vào Redis.
    Key format: recsys:for_you:<user_id>
    Trả về list chuỗi UUID bài hát hoặc None nếu chưa có cache.
    """
    cache_key = f"recsys:for_you:{user_id}"
    try:
        client = _get_redis_client()
        if client is not None:
            raw = client.get(cache_key)
            parsed = _parse_song_ids(raw)
            if parsed is not None:
                return parsed

        # Fallback về Django cache (hữu ích khi test local với LocMemCache)
        return _parse_song_ids(cache.get(cache_key))
    except Exception as e:
        logger.warning("Lỗi đọc cache gợi ý từ Redis cho user %s: %s", user_id, e)

    return None
