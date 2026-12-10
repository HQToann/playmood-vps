# music_platform/realtime_bus.py - Kafka Producer (publish_event) và Redis Pub/Sub (publish_room) cho hệ thống realtime
import json
import logging

from django.conf import settings
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction

logger = logging.getLogger(__name__)

# Định nghĩa danh sách các topic chuẩn giao tiếp với VM2 và VM4
TOPIC_SONG_PLAYED = "playmood.song.played"
TOPIC_SONG_LIKED = "playmood.song.liked"
TOPIC_SONG_PUBLISHED = "playmood.song.published"
TOPIC_SONG_RATED = "playmood.song.rated"
TOPIC_USER_FOLLOWED = "playmood.user.followed"
TOPIC_MOOD_UPDATED = "playmood.mood.updated"

_kafka_producer = None
_redis_client = None
_redis_url_cached = None

def _delivery_report(err, msg):
    """Callback kích hoạt khi tin nhắn gửi thành công hoặc thất bại tới kafka."""
    if err is not None:
        logger.error("Kafka delivery thất bại cho topic %s: %s", msg.topic(), err)

def build_kafka_client_config() -> dict:
    """Tạo dict cấu hình confluent_kafka Producer hỗ trợ PLAINTEXT, SASL_PLAINTEXT và TLS."""
    conf = {
        'bootstrap.servers': settings.KAFKA_BOOTSTRAP_SERVERS,
        'socket.timeout.ms': 2000,
        'message.timeout.ms': 3000,
    }
    username = getattr(settings, 'KAFKA_SASL_USERNAME', '') or ''
    password = getattr(settings, 'KAFKA_SASL_PASSWORD', '') or ''
    protocol = (getattr(settings, 'KAFKA_SECURITY_PROTOCOL', '') or '').strip().upper()
    if not protocol and username and password:
        protocol = 'SASL_PLAINTEXT'
    if protocol and protocol != 'PLAINTEXT':
        conf['security.protocol'] = protocol
    if 'SASL' in protocol or (username and password):
        conf['sasl.mechanism'] = getattr(settings, 'KAFKA_SASL_MECHANISM', 'PLAIN') or 'PLAIN'
        if username:
            conf['sasl.username'] = username
        if password:
            conf['sasl.password'] = password
    ca_loc = getattr(settings, 'KAFKA_SSL_CA_LOCATION', '') or ''
    if ca_loc:
        conf['ssl.ca.location'] = ca_loc
    return conf


def _get_producer():
    """Khởi tạo Kafka Producer singleton nếu KAFKA_ENABLED=True"""
    global _kafka_producer
    # Sửa: dùng 'settings' thay vì 'string'
    if not getattr(settings, 'KAFKA_ENABLED', False):
        return None
    if _kafka_producer is None:
        try:
            from confluent_kafka import Producer
            _kafka_producer = Producer(build_kafka_client_config())
        except Exception as e:
            logger.error("Không thể khởi tạo Kafka Producer: %s", e)
    return _kafka_producer

def publish_event(topic: str, key: str, payload: dict):
    """
    Bắn event sang Kafka (VM4)
    Nếu KAFKA_ENABLED=False thì tự động bỏ qua để không gây lỗi request HTTP
    """
    producer = _get_producer()
    if not producer:
        logger.debug("[KAFKA DISABLED] Bỏ qua event topic=%s key=%s", topic, key)
        return
    
    try:
        # Dùng DjangoJSONEncoder để tự động serialize an toàn UUID và datetime
        serialized_value = json.dumps(
            payload,
            ensure_ascii=False,
            cls=DjangoJSONEncoder
        ).encode('utf-8')

        # Sửa: đổi 'prodece' thành 'produce'
        producer.produce(
            topic=topic,
            key=str(key),
            value=serialized_value,
            on_delivery=_delivery_report  # Bắt lỗi bất đồng bộ nếu có
        )
        producer.poll(0)
    except Exception as e:
        logger.warning("Lỗi gửi event Kafka (topic=%s, key=%s): %s", topic, key, e)


def _get_redis_client():
    """Khởi tạo Redis client singleton dùng chung cho Pub/Sub tới Pod realtime."""
    global _redis_client, _redis_url_cached
    redis_url = getattr(settings, 'REDIS_URL', None)
    if not redis_url:
        return None
    if _redis_client is None or _redis_url_cached != redis_url:
        try:
            import redis
            _redis_client = redis.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=0.5,
                socket_connect_timeout=0.5,
            )
            _redis_url_cached = redis_url
        except Exception as e:
            logger.warning("Không thể khởi tạo Redis Pub/Sub client: %s", e)
            return None
    return _redis_client


def publish_room(room: str, payload: dict) -> None:
    """
    Phát sự kiện JSON lên kênh Redis Pub/Sub 'room:<room>' để Pod realtime đẩy qua WebSocket.
    Không ném exception ra ngoài nếu Redis tạm gián đoạn để tránh làm lỗi request HTTP.
    """
    if not room:
        return

    client = _get_redis_client()
    if not client:
        logger.debug("[REDIS DISABLED] Bỏ qua publish room=%s", room)
        return

    try:
        serialized_value = json.dumps(
            payload,
            ensure_ascii=False,
            cls=DjangoJSONEncoder,
        )
        client.publish(f"room:{room}", serialized_value)
    except Exception as e:
        logger.warning("Lỗi gửi event Redis Pub/Sub (room=%s): %s", room, e)


def publish_room_on_commit(room: str, payload: dict) -> None:
    """Đảm bảo sự kiện WebSocket chỉ phát sau khi transaction DB hiện tại đã commit thành công."""
    transaction.on_commit(lambda: publish_room(room, payload))