# realtime_service/main.py - Ứng dụng FastAPI, quản lý vòng đời lifespan (PostgreSQL pool, Redis Pub/Sub, Kafka worker) và các endpoint WebSocket / health

import asyncio
import json
import logging
import os
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

from . import config
from .auth_db import get_db_pool, get_user_from_session
from .ws_hub import WsHub
from .worker import run_kafka_worker

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MAX_CHAT_CONTENT_LENGTH = 2000
MAX_CHAT_IMAGE_URL_LENGTH = 500
ALLOWED_CHAT_IMAGE_HOSTS = {"res.cloudinary.com"}


def _validate_chat_image_url(raw_url) -> str | None:
    """Chỉ cho phép URL ảnh HTTPS trỏ tới host Cloudinary hợp lệ."""
    if raw_url is None:
        return None
    if not isinstance(raw_url, str):
        raise ValueError("URL ảnh không hợp lệ.")
    url = raw_url.strip()
    if not url:
        return None
    if len(url) > MAX_CHAT_IMAGE_URL_LENGTH:
        raise ValueError("URL ảnh vượt quá độ dài cho phép.")

    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.hostname.lower() not in ALLOWED_CHAT_IMAGE_HOSTS
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path
        or parsed.path == "/"
    ):
        raise ValueError("Chỉ chấp nhận URL ảnh HTTPS từ Cloudinary.")
    return url


def _get_cloudinary_cloud_name() -> str | None:
    """Trích xuất cloud_name từ CLOUDINARY_URL (nếu có trong môi trường)."""
    explicit = os.getenv("CLOUDINARY_CLOUD_NAME", "").strip()
    if explicit:
        return explicit
    cloudinary_url = os.getenv("CLOUDINARY_URL", "").strip()
    if cloudinary_url:
        parsed = urlparse(cloudinary_url)
        if parsed.hostname:
            return parsed.hostname
    return None


def _resolve_media_url(path: str | None) -> str | None:
    """Chuyển đường dẫn ảnh lưu trong DB (Cloudinary public_id hoặc URL) thành URL hoàn chỉnh."""
    if not path:
        return None
    raw = str(path).strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://", "/")):
        return raw
    cloud_name = _get_cloudinary_cloud_name()
    if cloud_name:
        return f"https://res.cloudinary.com/{cloud_name}/image/upload/f_auto,q_auto/{raw.lstrip('/')}"
    return f"/media/{raw.lstrip('/')}"


def _parse_optional_uuid(raw_val, field_name: str) -> str | None:
    """Kiểm tra và chuẩn hóa UUID tùy chọn cho các trường shared_*."""
    if raw_val is None:
        return None
    if not isinstance(raw_val, str):
        raise ValueError(f"{field_name} không hợp lệ.")
    val = raw_val.strip()
    if not val:
        return None
    try:
        return str(uuid.UUID(val))
    except ValueError as exc:
        raise ValueError(f"{field_name} không đúng định dạng UUID.") from exc


def _sanitize_chat_message_input(data: dict) -> tuple[str, str | None, dict[str, str | None]]:
    """Kiểm tra độ dài nội dung, image_url và các trường shared_* trước khi lưu DB."""
    raw_content = data.get("content", "")
    if raw_content is None:
        raw_content = ""
    if not isinstance(raw_content, str):
        raise ValueError("Nội dung tin nhắn không hợp lệ.")

    content = raw_content.strip()
    if len(content) > MAX_CHAT_CONTENT_LENGTH:
        raise ValueError(f"Nội dung tin nhắn không được vượt quá {MAX_CHAT_CONTENT_LENGTH} ký tự.")

    image_url = _validate_chat_image_url(data.get("image_url"))
    shared_ids = {
        "shared_song_id": _parse_optional_uuid(data.get("shared_song_id"), "shared_song_id"),
        "shared_album_id": _parse_optional_uuid(data.get("shared_album_id"), "shared_album_id"),
        "shared_playlist_id": _parse_optional_uuid(data.get("shared_playlist_id"), "shared_playlist_id"),
        "shared_post_id": _parse_optional_uuid(data.get("shared_post_id"), "shared_post_id"),
    }

    if not content and not image_url and not any(shared_ids.values()):
        raise ValueError("Tin nhắn phải có nội dung, ảnh hoặc đính kèm hợp lệ.")

    return content, image_url, shared_ids


hub = WsHub()
db_pool = None
redis_listener_task: asyncio.Task | None = None
kafka_worker_task: asyncio.Task | None = None
kafka_worker_status: dict = {"running": False, "last_error": None}


def _on_background_task_done(name: str):
    def _callback(task: asyncio.Task):
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error("[Lifespan] Background task '%s' dừng bất thường: %s", name, exc)
        else:
            logger.warning("[Lifespan] Background task '%s' đã thoát ngoài dự kiến.", name)
    return _callback


# 1. Lifespan: Quản lý vòng đời khởi động / tắt ứng dụng
@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool, redis_listener_task, kafka_worker_task
    logger.info("==> [PlayMood Realtime] Đang khởi động service...")
    
    # 1. Khởi tạo Connection Pool PostgreSQL
    try:
        db_pool = await get_db_pool()
    except Exception as e:
        logger.error("Không thể khởi tạo PostgreSQL pool: %s", e)

    # 2. Khởi tạo Redis kết nối và lắng nghe Pub/Sub (tự reconnect nếu mất kết nối)
    await hub.setup()
    redis_listener_task = asyncio.create_task(hub.start_redis_listener())
    redis_listener_task.add_done_callback(_on_background_task_done("redis_listener"))

    # 3. Khởi tạo Kafka Consumer Worker (nếu bật)
    kafka_worker_task = None
    if config.KAFKA_ENABLED and db_pool:
        kafka_worker_task = asyncio.create_task(
            run_kafka_worker(hub, db_pool, status=kafka_worker_status)
        )
        kafka_worker_task.add_done_callback(_on_background_task_done("kafka_worker"))

    logger.info("==> [PlayMood Realtime] Đã sẵn sàng phục vụ tại cổng %d", config.PORT)
    yield

    # Shutdown: Dọn dẹp tài nguyên
    logger.info("==> [PlayMood Realtime] Đang đóng tài nguyên...")
    for task in (redis_listener_task, kafka_worker_task):
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    if hub._redis is not None:
        try:
            await hub._redis.aclose()
        except Exception:
            pass
    if db_pool:
        await db_pool.close()
    logger.info("==> [PlayMood Realtime] Đã tắt an toàn.")


app = FastAPI(title="PlayMood Realtime Service", lifespan=lifespan)


# 2. Helper: Trích xuất sessionid, kiểm tra Origin và xác thực/kiểm tra lại phiên WS
def _extract_session_id(ws: WebSocket) -> str | None:
    headers = getattr(ws, "headers", None) or {}
    cookie_header = headers.get("cookie") or headers.get("Cookie") or ""
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith("sessionid="):
            return part[len("sessionid="):]
    cookies = getattr(ws, "cookies", None) or {}
    return cookies.get("sessionid")


def _parse_origins(raw: str) -> set[str]:
    origins: set[str] = set()
    for item in (raw or "").split(","):
        val = item.strip().rstrip("/")
        if not val:
            continue
        parsed = urlparse(val)
        if parsed.scheme and parsed.netloc:
            origins.add(f"{parsed.scheme.lower()}://{parsed.netloc.lower()}")
    return origins


def _get_allowed_ws_origins() -> set[str]:
    return (
        _parse_origins(getattr(config, "ALLOWED_WS_ORIGINS", ""))
        | _parse_origins(getattr(config, "FRONTEND_URL", ""))
    )


def _is_allowed_ws_origin(ws: WebSocket) -> bool:
    headers = getattr(ws, "headers", None) or {}
    origin = (headers.get("origin") or headers.get("Origin") or "").strip()
    allowed = _get_allowed_ws_origins()

    if origin:
        try:
            parsed = urlparse(origin)
        except ValueError:
            return False
        if not parsed.scheme or not parsed.netloc:
            return False
        normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        if allowed:
            return normalized in allowed
        host = (headers.get("host") or headers.get("Host") or "").strip().lower()
        return bool(host and parsed.netloc.lower() == host)

    # Khi đã cấu hình domain cho phép ở production, từ chối handshake thiếu Origin
    if allowed and not getattr(config, "DEBUG", False):
        return False
    return True


async def _authenticate_ws(ws: WebSocket) -> tuple[str | None, dict] | None:
    """Kiểm tra Origin và sessionid; tự đóng socket với mã 4003/4001 nếu không hợp lệ."""
    if not _is_allowed_ws_origin(ws):
        headers = getattr(ws, "headers", None) or {}
        logger.warning("[WS Auth] Từ chối WebSocket Origin không hợp lệ: %s", headers.get("origin") or "<missing>")
        await ws.close(code=4003)
        return None

    session_id = _extract_session_id(ws)
    user = await get_user_from_session(db_pool, session_id)
    if not user:
        await ws.close(code=4001)
        return None

    return session_id, user


async def _iter_ws_messages(
    ws: WebSocket,
    session_id: str | None,
    user_id: str,
    recheck_interval: float | None = None,
):
    """Đọc tin nhắn WebSocket và định kỳ kiểm tra lại phiên trong PostgreSQL."""
    configured = getattr(config, "WS_SESSION_RECHECK_INTERVAL", 60)
    interval = float(recheck_interval if recheck_interval is not None else configured)
    if interval <= 0:
        interval = 60.0

    loop = asyncio.get_running_loop()
    next_check = loop.time() + interval

    while True:
        remaining = max(0.05, next_check - loop.time())
        try:
            text = await asyncio.wait_for(ws.receive_text(), timeout=remaining)
        except asyncio.TimeoutError:
            fresh_user = await get_user_from_session(db_pool, session_id)
            if not fresh_user or str(fresh_user.get("id")) != str(user_id):
                logger.info("[WS Auth] Phiên của user %s đã hết hạn/thu hồi, đóng WebSocket.", user_id)
                try:
                    await ws.close(code=4001)
                except Exception:
                    pass
                return
            next_check = loop.time() + interval
            continue

        if loop.time() >= next_check:
            fresh_user = await get_user_from_session(db_pool, session_id)
            if not fresh_user or str(fresh_user.get("id")) != str(user_id):
                logger.info("[WS Auth] Phiên của user %s đã hết hạn/thu hồi, đóng WebSocket.", user_id)
                try:
                    await ws.close(code=4001)
                except Exception:
                    pass
                return
            next_check = loop.time() + interval

        yield text


# 3. Health Checks cho K3s (Liveness & Readiness)
@app.get("/health/")
async def health(type: str = "readiness"):
    if type == "liveness":
        return JSONResponse({"status": "alive"})

    # Readiness: Kiểm tra Redis ping, listener còn sống, DB pool và Kafka worker (nếu bật)
    checks = {}
    is_healthy = True

    if db_pool is not None:
        checks["database"] = "ok"
    else:
        checks["database"] = "not_ready"
        is_healthy = False

    try:
        if hub._redis is not None:
            await hub._redis.ping()
            checks["redis"] = "ok"
        else:
            checks["redis"] = "not_ready"
            is_healthy = False
    except Exception as e:
        checks["redis"] = f"error: {e}"
        is_healthy = False

    listener_alive = (
        hub.listener_running
        and redis_listener_task is not None
        and not redis_listener_task.done()
    )
    checks["redis_listener"] = "ok" if listener_alive else "down"
    if not listener_alive:
        is_healthy = False

    if config.KAFKA_ENABLED:
        kafka_alive = (
            kafka_worker_status.get("running", False)
            and kafka_worker_task is not None
            and not kafka_worker_task.done()
        )
        checks["kafka_worker"] = "ok" if kafka_alive else "down"
        if not kafka_alive:
            is_healthy = False
    else:
        checks["kafka_worker"] = "disabled"

    status_code = 200 if is_healthy else 503
    return JSONResponse(
        {"status": "healthy" if is_healthy else "unhealthy", "checks": checks},
        status_code=status_code,
    )


# 4. WebSocket: Thông báo cá nhân (/ws/notifications/)
@app.websocket("/ws/notifications/")
async def ws_notifications(ws: WebSocket):
    auth = await _authenticate_ws(ws)
    if not auth:
        return
    session_id, user = auth

    room = f"user_{user['id']}"
    await ws.accept()
    await hub.add(room, ws)
    logger.info("[WS Notifications] User %s (%s) đã kết nối.", user["username"], room)

    try:
        async for _text in _iter_ws_messages(ws, session_id, user["id"]):
            pass
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(room, ws)
        logger.info("[WS Notifications] User %s ngắt kết nối.", user["username"])


# 5. WebSocket: Hiện diện toàn cục & Bạn bè (/ws/chat/global/)
@app.websocket("/ws/chat/global/")
async def ws_global(ws: WebSocket):
    auth = await _authenticate_ws(ws)
    if not auth:
        return
    session_id, user = auth

    room = f"user_global_{user['id']}"
    await ws.accept()
    await hub.add(room, ws)
    conn_id, became_online = await hub.register_presence(user["id"])

    # Lấy danh sách bạn bè (follow chéo) để nhận snapshot hiện tại và thông báo khi mới Online
    friend_ids = await _get_friend_ids(user["id"])
    try:
        online_friend_ids = await hub.get_online_user_ids(friend_ids)
        await ws.send_text(json.dumps({
            "type": "presence_snapshot",
            "online_user_ids": online_friend_ids,
        }))
    except Exception:
        pass

    if became_online:
        for fid in friend_ids:
            await hub.publish(f"user_global_{fid}", {
                "type": "presence_update",
                "user_id": user["id"],
                "status": "online",
            })
        logger.info("[WS Global] User %s online (first connection).", user["username"])
    else:
        logger.debug("[WS Global] User %s mở thêm tab kết nối.", user["username"])

    try:
        async for text in _iter_ws_messages(ws, session_id, user["id"]):
            try:
                data = json.loads(text)
            except Exception:
                continue
            if isinstance(data, dict) and data.get("type") == "heartbeat":
                await hub.refresh_presence(user["id"], conn_id)
                await ws.send_text(json.dumps({"type": "heartbeat_ack"}))
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        await hub.remove(room, ws)
        became_offline = await hub.unregister_presence(user["id"], conn_id)
        if became_offline:
            try:
                offline_targets = await _get_friend_ids(user["id"])
            except Exception:
                offline_targets = friend_ids
            for fid in offline_targets:
                await hub.publish(f"user_global_{fid}", {
                    "type": "presence_update",
                    "user_id": user["id"],
                    "status": "offline",
                })
            logger.info("[WS Global] User %s offline (last connection closed).", user["username"])
        else:
            logger.debug("[WS Global] User %s đóng 1 tab, vẫn còn kết nối khác.", user["username"])


# 6. WebSocket: Trò chuyện 1-1 (/ws/chat/conversation/{conv_id}/)
@app.websocket("/ws/chat/conversation/{conv_id}/")
async def ws_chat(ws: WebSocket, conv_id: str):
    auth = await _authenticate_ws(ws)
    if not auth:
        return
    session_id, user = auth

    # Kiểm tra quyền truy cập vào đoạn chat
    has_access = await _check_conversation_access(user["id"], conv_id)
    if not has_access:
        await ws.close(code=4003)
        return

    room = f"chat_{conv_id}"
    await ws.accept()
    await hub.add(room, ws)
    logger.info("[WS Chat] User %s vào phòng %s", user["username"], room)

    try:
        async for text in _iter_ws_messages(ws, session_id, user["id"]):
            data = json.loads(text)
            event_type = data.get("type")

            # 1. Gửi tin nhắn mới
            if event_type == "send_message":
                try:
                    new_msg = await _create_message(user, conv_id, data)
                except ValueError as exc:
                    logger.warning("[WS Chat] Từ chối tin nhắn không hợp lệ từ %s: %s", user["username"], exc)
                    await ws.send_text(json.dumps({"type": "error", "message": str(exc)}))
                    continue

                if new_msg:
                    # Phát sóng tin nhắn cho tất cả người trong phòng chat
                    await hub.publish(room, {
                        "type": "new_message",
                        "data": new_msg
                    })
                    # Bắn thông báo Toast chuông cho người nhận ở màn hình ngoài (plain text, client render qua textContent)
                    recipients = await _get_other_participants(conv_id, user["id"])
                    content_preview = " ".join((new_msg.get("content") or "").split())
                    short_content = (content_preview[:50] + "...") if len(content_preview) > 50 else content_preview
                    for rid in recipients:
                        await hub.publish(f"user_{rid}", {
                            "message": "new_chat_message",
                            "notification": {
                                "title": f"Tin nhắn từ {user['username']}",
                                "message": short_content or "Đã gửi một đính kèm",
                            },
                        })

            # 2. Đang gõ tin nhắn (Typing indicator)
            elif event_type == "typing_status":
                await hub.publish(room, {
                    "type": "typing_status",
                    "user_id": user["id"],
                    "is_typing": data.get("is_typing", False),
                })

            # 3. Đánh dấu đã đọc (Read receipt)
            elif event_type == "mark_read":
                updated_count = await _mark_messages_read(conv_id, user["id"])
                if updated_count > 0:
                    await hub.publish(room, {
                        "type": "read_receipt",
                        "user_id": user["id"],
                    })

    except (WebSocketDisconnect, Exception):
        pass
    finally:
        await hub.remove(room, ws)
        logger.info("[WS Chat] User %s rời phòng %s", user["username"], room)


# 7. WebSocket: Bảng tin (/ws/feed/)
@app.websocket("/ws/feed/")
async def ws_feed(ws: WebSocket):
    auth = await _authenticate_ws(ws)
    if not auth:
        return
    session_id, user = auth

    room = "live_feed"
    await ws.accept()
    await hub.add(room, ws)

    try:
        async for _text in _iter_ws_messages(ws, session_id, user["id"]):
            pass
    except WebSocketDisconnect:
        pass
    finally:
        await hub.remove(room, ws)


# 8. Database Helpers (asyncpg)
async def _get_friend_ids(user_id: str) -> list[str]:
    """Lấy danh sách ID bạn bè (theo dõi lẫn nhau) từ bảng social_follow."""
    if not db_pool:
        return []
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT f1.follower_id::text
                FROM social_follow f1
                INNER JOIN social_follow f2
                  ON f1.follower_id = f2.following_id
                 AND f1.following_id = f2.follower_id
                WHERE f1.following_id = $1::uuid
                """,
                user_id,
            )
            return [r["follower_id"] for r in rows]
    except Exception as e:
        logger.error("Lỗi lấy danh sách bạn bè: %s", e)
        return []


async def _check_conversation_access(user_id: str, conv_id: str) -> bool:
    """Kiểm tra xem người dùng có phải thành viên của cuộc trò chuyện hay không."""
    if not db_pool:
        return False
    try:
        async with db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT 1 FROM chat_conversation_participants
                WHERE conversation_id = $1::uuid AND user_id = $2::uuid
                """,
                conv_id, user_id,
            )
            return row is not None
    except Exception as e:
        logger.error("Lỗi kiểm tra quyền conversation: %s", e)
        return False


async def _fetch_shared_attachments(conn, shared_ids: dict[str, str | None]) -> dict:
    """Kiểm tra tồn tại và lấy metadata cho các đối tượng chia sẻ (song/album/playlist/post)."""
    attachments = {
        "shared_song": None,
        "shared_album": None,
        "shared_playlist": None,
        "shared_post": None,
    }

    if shared_ids["shared_song_id"]:
        song_row = await conn.fetchrow(
            """
            SELECT id::text, title, cover_image
            FROM music_song
            WHERE id = $1::uuid AND status = 'published' AND hidden_by_admin = FALSE
            """,
            shared_ids["shared_song_id"],
        )
        if not song_row:
            raise ValueError("Bài hát đính kèm không tồn tại hoặc chưa phát hành.")
        attachments["shared_song"] = {
            "id": song_row["id"],
            "title": song_row["title"],
            "cover_image": _resolve_media_url(song_row["cover_image"]),
        }

    if shared_ids["shared_album_id"]:
        album_row = await conn.fetchrow(
            """
            SELECT id::text, title, cover_image
            FROM music_album
            WHERE id = $1::uuid AND status = 'published'
            """,
            shared_ids["shared_album_id"],
        )
        if not album_row:
            raise ValueError("Album đính kèm không tồn tại hoặc chưa phát hành.")
        attachments["shared_album"] = {
            "id": album_row["id"],
            "title": album_row["title"],
            "cover_image": _resolve_media_url(album_row["cover_image"]),
        }

    if shared_ids["shared_playlist_id"]:
        playlist_row = await conn.fetchrow(
            """
            SELECT id::text, title, cover_image
            FROM playlists_playlist
            WHERE id = $1::uuid
            """,
            shared_ids["shared_playlist_id"],
        )
        if not playlist_row:
            raise ValueError("Playlist đính kèm không tồn tại.")
        attachments["shared_playlist"] = {
            "id": playlist_row["id"],
            "title": playlist_row["title"],
            "cover_image": _resolve_media_url(playlist_row["cover_image"]),
        }

    if shared_ids["shared_post_id"]:
        post_row = await conn.fetchrow(
            """
            SELECT p.id::text, p.content, COALESCE(u.username, 'Người dùng') AS author, u.avatar AS author_avatar
            FROM posts_post p
            LEFT JOIN accounts_user u ON p.author_id = u.id
            WHERE p.id = $1::uuid
            """,
            shared_ids["shared_post_id"],
        )
        if not post_row:
            raise ValueError("Bài viết đính kèm không tồn tại.")
        attachments["shared_post"] = {
            "id": post_row["id"],
            "content": post_row["content"],
            "author": post_row["author"],
            "author_name": post_row["author"],
            "author_avatar": _resolve_media_url(post_row["author_avatar"]),
        }

    return attachments


async def _create_message(user: dict, conv_id: str, data: dict) -> dict | None:
    """Tạo tin nhắn mới trong PostgreSQL (hỗ trợ cả shared_*) và cập nhật updated_at của Conversation."""
    content, image_url, shared_ids = _sanitize_chat_message_input(data)
    if not db_pool:
        return None

    try:
        new_msg_id = str(uuid.uuid4())
        async with db_pool.acquire() as conn:
            async with conn.transaction():
                attachments = await _fetch_shared_attachments(conn, shared_ids)

                # 1. Thêm tin nhắn mới vào bảng chat_message
                row = await conn.fetchrow(
                    """
                    INSERT INTO chat_message
                      (id, conversation_id, sender_id, content, image_url,
                       shared_song_id, shared_album_id, shared_playlist_id, shared_post_id,
                       is_read, reactions, created_at)
                    VALUES
                      ($1::uuid, $2::uuid, $3::uuid, $4, $5,
                       $6::uuid, $7::uuid, $8::uuid, $9::uuid,
                       FALSE, '{}'::jsonb, NOW())
                    RETURNING id::text, content, image_url, created_at::text
                    """,
                    new_msg_id,
                    conv_id,
                    user["id"],
                    content,
                    image_url,
                    shared_ids["shared_song_id"],
                    shared_ids["shared_album_id"],
                    shared_ids["shared_playlist_id"],
                    shared_ids["shared_post_id"],
                )
                # 2. Đẩy conversation lên đầu danh sách chat
                await conn.execute(
                    "UPDATE chat_conversation SET updated_at = NOW() WHERE id = $1::uuid",
                    conv_id,
                )

        return {
            "id": row["id"],
            "conversation_id": conv_id,
            "sender": {
                "id": user["id"],
                "username": user["username"],
            },
            "content": row["content"],
            "image_url": row["image_url"],
            "shared_song": attachments["shared_song"],
            "shared_album": attachments["shared_album"],
            "shared_playlist": attachments["shared_playlist"],
            "shared_post": attachments["shared_post"],
            "is_read": False,
            "created_at": row["created_at"],
        }
    except ValueError:
        raise
    except Exception as e:
        logger.error("Lỗi lưu tin nhắn vào DB: %s", e)
        return None


async def _mark_messages_read(conv_id: str, user_id: str) -> int:
    """Đánh dấu tất cả tin nhắn gửi cho mình trong phòng chat thành đã đọc."""
    if not db_pool:
        return 0
    try:
        async with db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE chat_message
                SET is_read = TRUE
                WHERE conversation_id = $1::uuid
                  AND sender_id != $2::uuid
                  AND is_read = FALSE
                """,
                conv_id, user_id,
            )
            return int(result.split()[-1])
    except Exception as e:
        logger.error("Lỗi đánh dấu tin nhắn đã đọc: %s", e)
        return 0


async def _get_other_participants(conv_id: str, current_user_id: str) -> list[str]:
    """Lấy danh sách ID các thành viên khác trong phòng chat."""
    if not db_pool:
        return []
    try:
        async with db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT user_id::text
                FROM chat_conversation_participants
                WHERE conversation_id = $1::uuid AND user_id != $2::uuid
                """,
                conv_id, current_user_id,
            )
            return [r["user_id"] for r in rows]
    except Exception:
        return []