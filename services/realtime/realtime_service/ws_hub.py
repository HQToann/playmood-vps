# realtime_service/ws_hub.py - quản lý các phòng kết nối WebSocket trong RAM và đồng bộ tin nhắn liên Pod qua Redis Pub/Sub

import asyncio
import json
import logging
import uuid
from typing import Dict, Set
from urllib.parse import urlparse, urlunparse
import redis.asyncio as aioredis
from fastapi import WebSocket
from . import config

logger = logging.getLogger(__name__)


def _mask_redis_url(raw_url: str) -> str:
    """Che mật khẩu trong Redis URL trước khi ghi ra log."""
    if not raw_url:
        return ""
    try:
        parsed = urlparse(raw_url)
        if parsed.password:
            user_part = parsed.username or ""
            host_part = parsed.hostname or ""
            port_part = f":{parsed.port}" if parsed.port else ""
            masked_netloc = f"{user_part}:***@{host_part}{port_part}"
            return urlunparse(parsed._replace(netloc=masked_netloc))
    except Exception:
        pass
    return raw_url


def _scrub_redis_secret(message: object, raw_url: str) -> str:
    text = str(message)
    try:
        password = urlparse(raw_url).password
        if password:
            text = text.replace(password, "***")
    except Exception:
        pass
    return text


class WsHub:
    """
    Hub trung tâm quản lý các phiên kết nối WebSocket và điều phối tin nhắn.
    Kết hợp lưu trữ kết nối trong RAM và đồng bộ liên Pod qua Redis Pub/Sub.
    """
    PRESENCE_TTL_SECONDS = 90

    def __init__(self):
        # Lưu các socket kết nối nội bộ theo từng phòng: { "room_name": {ws1, ws2, ...} }
        self._rooms: Dict[str, Set[WebSocket]] = {}
        # Theo dõi các conn_id cục bộ theo user để đếm multi-tab khi Redis tạm gián đoạn
        self._local_presence: Dict[str, Set[str]] = {}
        self._lock = asyncio.Lock()
        self._redis: aioredis.Redis | None = None
        self.listener_running: bool = False
        # Định danh duy nhất cho mỗi Pod để bỏ qua gói tin Redis do chính Pod này phát ra
        self.origin_id = str(uuid.uuid4())

    async def setup(self):
        """Khởi tạo kết nối tới Redis (gọi trong lifespan startup hoặc khi reconnect)."""
        try:
            if self._redis is not None:
                try:
                    await self._redis.aclose()
                except Exception:
                    pass
            self._redis = aioredis.from_url(
                config.REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=2.0,
                health_check_interval=30,
            )
            # Ping kiểm tra kết nối tới Redis VM3
            await self._redis.ping()
            logger.info("Kết nối Redis Pub/Sub (%s) thành công.", _mask_redis_url(config.REDIS_URL))
        except Exception as e:
            logger.error("Không thể kết nối tới Redis Pub/Sub (%s): %s", _mask_redis_url(config.REDIS_URL), _scrub_redis_secret(e, config.REDIS_URL))

    async def add(self, room: str, ws: WebSocket):
        """Thêm kết nối WebSocket vào một phòng cụ thể."""
        async with self._lock:
            if room not in self._rooms:
                self._rooms[room] = set()
            self._rooms[room].add(ws)
            logger.debug("[WsHub] Socket đã tham gia phòng '%s' (Tổng: %d)", room, len(self._rooms[room]))

    async def remove(self, room: str, ws: WebSocket):
        """Xóa kết nối WebSocket khỏi phòng khi ngắt kết nối."""
        async with self._lock:
            if room in self._rooms:
                self._rooms[room].discard(ws)
                if not self._rooms[room]:
                    del self._rooms[room]
                logger.debug("[WsHub] Socket đã rời khỏi phòng '%s'", room)

    @staticmethod
    def _presence_key(user_id: str) -> str:
        return f"presence:conns:{user_id}"

    async def register_presence(self, user_id: str) -> tuple[str, bool]:
        """Đăng ký một kết nối global presence cho user; trả về (conn_id, became_online)."""
        uid = str(user_id)
        conn_id = f"{self.origin_id}:{uuid.uuid4()}"
        async with self._lock:
            self._local_presence.setdefault(uid, set()).add(conn_id)
            local_count = len(self._local_presence[uid])

        if self._redis is not None:
            try:
                key = self._presence_key(uid)
                await self._redis.sadd(key, conn_id)
                await self._redis.expire(key, self.PRESENCE_TTL_SECONDS)
                count = int(await self._redis.scard(key))
                return conn_id, count == 1
            except Exception as e:
                logger.warning("[WsHub] Lỗi register_presence trên Redis cho user %s: %s", uid, e)

        return conn_id, local_count == 1

    async def refresh_presence(self, user_id: str, conn_id: str) -> None:
        """Làm mới TTL của kết nối presence khi nhận heartbeat từ client."""
        if self._redis is None:
            return
        try:
            key = self._presence_key(str(user_id))
            await self._redis.sadd(key, conn_id)
            await self._redis.expire(key, self.PRESENCE_TTL_SECONDS)
        except Exception as e:
            logger.warning("[WsHub] Lỗi refresh_presence trên Redis cho user %s: %s", user_id, e)

    async def unregister_presence(self, user_id: str, conn_id: str) -> bool:
        """Hủy đăng ký kết nối khi client đóng; trả về True chỉ khi kết nối cuối cùng đã đóng."""
        uid = str(user_id)
        async with self._lock:
            conns = self._local_presence.get(uid)
            if conns is not None:
                conns.discard(conn_id)
                if not conns:
                    del self._local_presence[uid]
            local_count = len(self._local_presence.get(uid, ()))

        if self._redis is not None:
            try:
                key = self._presence_key(uid)
                await self._redis.srem(key, conn_id)
                count = int(await self._redis.scard(key))
                return count == 0
            except Exception as e:
                logger.warning("[WsHub] Lỗi unregister_presence trên Redis cho user %s: %s", uid, e)

        return local_count == 0

    async def get_online_user_ids(self, user_ids: list[str]) -> list[str]:
        """Trả về tập con user_ids hiện còn ít nhất 1 kết nối active (liên Pod qua Redis hoặc local)."""
        clean_ids = [str(uid) for uid in dict.fromkeys(user_ids) if uid]
        if not clean_ids:
            return []

        if self._redis is not None:
            try:
                pipeline_fn = getattr(self._redis, "pipeline", None)
                if callable(pipeline_fn):
                    async with pipeline_fn(transaction=False) as pipe:
                        for uid in clean_ids:
                            pipe.scard(self._presence_key(uid))
                        counts = await pipe.execute()
                else:
                    counts = [await self._redis.scard(self._presence_key(uid)) for uid in clean_ids]
                return [uid for uid, count in zip(clean_ids, counts) if int(count or 0) > 0]
            except Exception as e:
                logger.warning("[WsHub] Lỗi get_online_user_ids trên Redis: %s", e)

        async with self._lock:
            return [
                uid for uid in clean_ids
                if len(self._local_presence.get(uid, ())) > 0
                or len(self._rooms.get(f"user_global_{uid}", ())) > 0
            ]

    async def broadcast(self, room: str, payload: dict):
        """
        Gửi dữ liệu trực tiếp đến tất cả các client đang kết nối trong phòng trên Pod này.
        Tự động phát hiện và dọn dẹp các kết nối bị đứt.
        """
        text_data = json.dumps(payload)
        
        async with self._lock:
            sockets = set(self._rooms.get(room, set()))

        if not sockets:
            return

        dead_sockets = set()
        for ws in sockets:
            try:
                await ws.send_text(text_data)
            except Exception:
                dead_sockets.add(ws)

        # Dọn dẹp các socket đã chết
        if dead_sockets:
            async with self._lock:
                current_room_sockets = self._rooms.get(room, set())
                for dead_ws in dead_sockets:
                    current_room_sockets.discard(dead_ws)
                if not current_room_sockets and room in self._rooms:
                    del self._rooms[room]

    async def publish(self, room: str, payload: dict):
        """
        1. Gửi tin cho các client nội bộ trên Pod này trước (không có độ trễ).
        2. Bắn sự kiện lên Redis Pub/Sub để các Pod khác cùng nhận được.
        """
        await self.broadcast(room, payload)

        if self._redis:
            try:
                channel = f"room:{room}"
                redis_payload = {**payload, "_origin": self.origin_id}
                await self._redis.publish(channel, json.dumps(redis_payload))
            except Exception as e:
                logger.warning("[WsHub] Không thể publish lên Redis channel 'room:%s': %s", room, e)

    async def start_redis_listener(
        self,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        max_attempts: int | None = None,
    ):
        """
        Task chạy nền liên tục: Lắng nghe Redis Pub/Sub trên pattern 'room:*'.
        Tự động kết nối lại với exponential backoff khi Redis ngắt kết nối hoặc restart.
        """
        delay = base_delay
        attempts = 0

        while max_attempts is None or attempts < max_attempts:
            attempts += 1
            pubsub = None
            try:
                if self._redis is None:
                    await self.setup()
                if self._redis is None:
                    raise ConnectionError("Redis client chưa sẵn sàng.")

                await self._redis.ping()
                pubsub = self._redis.pubsub()
                await pubsub.psubscribe("room:*")
                self.listener_running = True
                delay = base_delay
                logger.info("[WsHub] Đã bắt đầu lắng nghe Redis Pub/Sub trên kênh 'room:*'")

                async for message in pubsub.listen():
                    if message and message.get("type") == "pmessage":
                        try:
                            channel = message.get("channel", "")
                            room = channel[len("room:"):]
                            data = json.loads(message.get("data", "{}"))
                            if isinstance(data, dict):
                                origin = data.pop("_origin", None)
                                if origin and origin == self.origin_id:
                                    continue
                            await self.broadcast(room, data)
                        except Exception as e:
                            logger.warning("[WsHub] Lỗi giải mã message từ Redis Pub/Sub: %s", e)

                if max_attempts is not None and attempts >= max_attempts:
                    break
                logger.warning("[WsHub] Luồng Redis Pub/Sub kết thúc bất ngờ, thử kết nối lại sau %.1fs...", delay)
            except asyncio.CancelledError:
                logger.info("[WsHub] Redis listener nhận tín hiệu dừng.")
                raise
            except Exception as e:
                logger.error("[WsHub] Mất kết nối Redis listener (%s). Thử kết nối lại sau %.1fs...", _scrub_redis_secret(e, config.REDIS_URL), delay)
                # Tạo lại kết nối Redis ở vòng lặp kế tiếp để tránh giữ socket hỏng
                self._redis = None
            finally:
                self.listener_running = False
                if pubsub is not None:
                    try:
                        await pubsub.punsubscribe("room:*")
                    except Exception:
                        pass
                    try:
                        await pubsub.close()
                    except Exception:
                        pass

            if max_attempts is not None and attempts >= max_attempts:
                break

            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay)