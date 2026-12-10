# recommender/config.py - Tham số mô hình (K_NEIGHBORS, MIN_SIMILARITY, TOP_K), cấu hình Kafka, PostgreSQL, Redis và đường dẫn dữ liệu

from pathlib import Path
from decouple import Csv, config

# path dữ liệu thử nghiệm
BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
RAW_DATA_DIR = DATA_DIR / "raw"
PROCESSED_DATA_DIR = DATA_DIR / "processed"
PROCESSED_INTERACTIONS_FILE = PROCESSED_DATA_DIR / "interactions.csv"
PROCESSED_SONGS_FILE = PROCESSED_DATA_DIR / "songs.csv"

# kết nối với csdl (vm3)
DB_HOST = config("RECSYS_DB_HOST", default="192.168.1.30")
DB_PORT = config("RECSYS_DB_PORT", default="5432")
DB_NAME = config("RECSYS_DB_NAME", default="playmood_db")
DB_SCHEMA = config("RECSYS_DB_SCHEMA", default="recsys")
DB_USER = config("RECSYS_DB_USER", default="recsys_user")
DB_PASSWORD = config("RECSYS_DB_PASSWORD", default="")

# kết nối với Redis cache (vm3) để lưu key recsys:for_you:<user_id> cho Web đọc
REDIS_URL = config("REDIS_URL", default="")
RECSYS_CACHE_TTL = config("RECSYS_CACHE_TTL", default=3600, cast=int)
RECSYS_CACHE_TOP_K = config("RECSYS_CACHE_TOP_K", default=20, cast=int)

# kết nối với Kafka (vm4)
KAFKA_BOOTSTRAP_SERVERS = config("KAFKA_BOOTSTRAP_SERVERS", default="192.168.1.40:9092")
KAFKA_RECSYS_GROUP_ID = config("KAFKA_RECSYS_GROUP_ID", default="recommender-service")
KAFKA_GROUP_ID = KAFKA_RECSYS_GROUP_ID  # alias tương thích ngược
KAFKA_AUTO_OFFSET_RESET = config("KAFKA_AUTO_OFFSET_RESET", default="latest")
KAFKA_TOPIC_USER_EVENTS = config("KAFKA_TOPIC_USER_EVENTS", default="playmood.user_events")
KAFKA_INPUT_TOPICS = list(
    config(
        "KAFKA_INPUT_TOPICS",
        default="playmood.song.played,playmood.song.liked,playmood.song.rated,playmood.user_events",
        cast=Csv(),
    )
)
KAFKA_TOPIC_RECOMMENDATIONS = config("KAFKA_TOPIC_RECOMMENDATIONS", default="playmood.recommendations")
KAFKA_SECURITY_PROTOCOL = config("KAFKA_SECURITY_PROTOCOL", default="")
KAFKA_SASL_MECHANISM = config("KAFKA_SASL_MECHANISM", default="PLAIN")
KAFKA_SASL_USERNAME = config("KAFKA_SASL_USERNAME", default="")
KAFKA_SASL_PASSWORD = config("KAFKA_SASL_PASSWORD", default="")
KAFKA_SSL_CA_LOCATION = config("KAFKA_SSL_CA_LOCATION", default="")


def build_kafka_client_config(base: dict | None = None) -> dict:
    """Bổ sung cấu hình SASL/TLS vào Kafka Consumer/Producer khi có khai báo trong env."""
    conf = dict(base or {})
    conf.setdefault("bootstrap.servers", KAFKA_BOOTSTRAP_SERVERS)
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

# Tham số xử lý theo lô & tính lại tương tác idempotent (R5)
RECSYS_BATCH_SIZE = config("RECSYS_BATCH_SIZE", default=50, cast=int)
RECSYS_BATCH_POLL_TIMEOUT = config("RECSYS_BATCH_POLL_TIMEOUT", default=0.5, cast=float)
RECSYS_REFIT_EVERY_N_EVENTS = config("RECSYS_REFIT_EVERY_N_EVENTS", default=50, cast=int)
RECSYS_REFIT_INTERVAL_SECONDS = config("RECSYS_REFIT_INTERVAL_SECONDS", default=300, cast=int)
RECSYS_MAX_EVENT_RETRIES = config("RECSYS_MAX_EVENT_RETRIES", default=3, cast=int)
LIKE_WEIGHT = config("RECSYS_LIKE_WEIGHT", default=3, cast=int)
MIN_POSITIVE_RATING = config("RECSYS_MIN_POSITIVE_RATING", default=3, cast=int)

# các tham số của mô hình
TOP_K = config("RECSYS_TOP_K", default=5, cast=int)                # Số bài hát gợi ý trả về (Top 5)
K_NEIGHBORS = config("RECSYS_K_NEIGHBORS", default=20, cast=int)   # Số hồ sơ láng giềng Cosine gần nhất
MAX_USERS = config("RECSYS_MAX_USERS", default=100, cast=int)      # Giới hạn hồ sơ tập thử nghiệm
MAX_SONGS = config("RECSYS_MAX_SONGS", default=500, cast=int)      # Giới hạn bài hát phổ biến tập thử nghiệm
MIN_SIMILARITY = config("RECSYS_MIN_SIMILARITY", default=0.0, cast=float)

# tham số đánh giá mô hình
TEST_RATIO = config("RECSYS_TEST_RATIO", default=0.2, cast=float)  # Tỷ lệ giữ lại kiểm tra cho mỗi hồ sơ
RANDOM_SEED = config("RECSYS_RANDOM_SEED", default=42, cast=int)
