# realtime_service/config.py - Đọc biến môi trường cấu hình DB, Redis, Kafka, Port

from decouple import config

# 1. PostgreSQL (VM3)
DB_HOST     = config("DB_HOST", default="192.168.1.30")
DB_PORT     = config("DB_PORT", cast=int, default=5432)
DB_NAME     = config("DB_NAME", default="playmood_db")
DB_USER     = config("DB_USER", default="playmood_user")
DB_PASSWORD = config("DB_PASSWORD", default="")

# 2. Redis (VM3)
REDIS_URL   = config("REDIS_URL", default="redis://192.168.1.30:6379/0")

# 3. Kafka (VM4)
KAFKA_ENABLED           = config("KAFKA_ENABLED", cast=bool, default=False)
KAFKA_BOOTSTRAP_SERVERS = config("KAFKA_BOOTSTRAP_SERVERS", default="192.168.1.40:9092")
KAFKA_CONSUMER_GROUP    = config("KAFKA_CONSUMER_GROUP", default="realtime-service")
KAFKA_SECURITY_PROTOCOL = config("KAFKA_SECURITY_PROTOCOL", default="")
KAFKA_SASL_MECHANISM    = config("KAFKA_SASL_MECHANISM", default="PLAIN")
KAFKA_SASL_USERNAME     = config("KAFKA_SASL_USERNAME", default="")
KAFKA_SASL_PASSWORD     = config("KAFKA_SASL_PASSWORD", default="")
KAFKA_SSL_CA_LOCATION   = config("KAFKA_SSL_CA_LOCATION", default="")

# Danh sách Topic Kafka cần lắng nghe
KAFKA_TOPICS = [
    "playmood.song.published",
    "playmood.user.followed",
]


def build_kafka_client_config() -> dict:
    """Tạo dict cấu hình Kafka Consumer hỗ trợ PLAINTEXT, SASL_PLAINTEXT và TLS."""
    conf = {
        "bootstrap.servers": KAFKA_BOOTSTRAP_SERVERS,
        "group.id": KAFKA_CONSUMER_GROUP,
        "auto.offset.reset": "latest",
        "enable.auto.commit": True,
        "session.timeout.ms": 6000,
    }
    protocol = (KAFKA_SECURITY_PROTOCOL or "").strip().upper()
    if not protocol and KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD:
        protocol = "SASL_PLAINTEXT"
    if protocol and protocol != "PLAINTEXT":
        conf["security.protocol"] = protocol
    if "SASL" in protocol or (KAFKA_SASL_USERNAME and KAFKA_SASL_PASSWORD):
        conf["sasl.mechanism"] = KAFKA_SASL_MECHANISM or "PLAIN"
        if KAFKA_SASL_USERNAME:
            conf["sasl.username"] = KAFKA_SASL_USERNAME
        if KAFKA_SASL_PASSWORD:
            conf["sasl.password"] = KAFKA_SASL_PASSWORD
    if KAFKA_SSL_CA_LOCATION:
        conf["ssl.ca.location"] = KAFKA_SSL_CA_LOCATION
    return conf

# 4. Cấu hình ứng dụng & bảo mật WebSocket
SECRET_KEY                  = config("SECRET_KEY", default="insecure-secret-key-for-dev")
DEBUG                       = config("DEBUG", cast=bool, default=False)
PORT                        = config("PORT", cast=int, default=8001)
FRONTEND_URL                = config("FRONTEND_URL", default="")
ALLOWED_WS_ORIGINS          = config("ALLOWED_WS_ORIGINS", default="")
WS_SESSION_RECHECK_INTERVAL = config("WS_SESSION_RECHECK_INTERVAL", cast=int, default=60)