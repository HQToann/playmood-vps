# recommender/main.py - Tiêu thụ event Kafka theo lô, tính lại bảng tương tác idempotent từ bảng nguồn PostgreSQL, huấn luyện lại mô hình có tiết lưu và ghi cache gợi ý Redis

import json
import logging
import os
import signal
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from confluent_kafka import Consumer, KafkaError, Producer, TopicPartition

from .config import (
    KAFKA_AUTO_OFFSET_RESET,
    KAFKA_BOOTSTRAP_SERVERS,
    KAFKA_INPUT_TOPICS,
    KAFKA_RECSYS_GROUP_ID,
    KAFKA_TOPIC_RECOMMENDATIONS,
    KAFKA_TOPIC_USER_EVENTS,
    RECSYS_BATCH_POLL_TIMEOUT,
    RECSYS_BATCH_SIZE,
    RECSYS_CACHE_TOP_K,
    RECSYS_CACHE_TTL,
    RECSYS_MAX_EVENT_RETRIES,
    RECSYS_REFIT_EVERY_N_EVENTS,
    RECSYS_REFIT_INTERVAL_SECONDS,
    REDIS_URL,
    TOP_K,
    build_kafka_client_config,
)

# alias để dùng trong class
KAFKA_GROUP_ID = KAFKA_RECSYS_GROUP_ID
from .cosine_cf import CosineCFRecommender
from .data_prep import (
    InteractionDataset,
    close_db_pool,
    ensure_recsys_tables,
    load_from_csv,
    load_from_postgres,
    recompute_interactions_from_sources,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
)
logger = logging.getLogger("playmood.recommender.worker")

# "postgres" khi chạy hệ thống thật nối VM3; "csv" nếu muốn test Kafka mà chưa bật PostgreSQL
DATA_SOURCE = os.getenv("RECSYS_DATA_SOURCE", "postgres").strip().lower()


class RecommenderWorker:
    """Kafka Worker chạy trên VM2: nhận tín hiệu sự kiện -> tính lại DB từ bảng nguồn -> refit định kỳ -> cache Redis + xuất gợi ý."""

    def __init__(self, data_source: str = DATA_SOURCE) -> None:
        self.data_source = data_source
        self.running = True
        self.dataset: Optional[InteractionDataset] = None
        self.model = CosineCFRecommender()
        self.input_topics = list(dict.fromkeys([*KAFKA_INPUT_TOPICS, KAFKA_TOPIC_USER_EVENTS]))
        self._events_since_fit = 0
        self._last_fit_ts = 0.0
        self._tables_ensured = False
        self._health_file = os.getenv("RECSYS_HEALTH_FILE", "/tmp/recommender_healthy")

        self.redis_client: Optional[Any] = None
        if REDIS_URL:
            import redis
            self.redis_client = redis.from_url(REDIS_URL, decode_responses=True)

        self.consumer = Consumer(
            build_kafka_client_config(
                {
                    "bootstrap.servers": KAFKA_BOOTSTRAP_SERVERS,
                    "group.id": KAFKA_GROUP_ID,
                    "auto.offset.reset": KAFKA_AUTO_OFFSET_RESET,
                    "enable.auto.commit": False,
                }
            )
        )
        self.producer = Producer(
            build_kafka_client_config(
                {
                    "bootstrap.servers": KAFKA_BOOTSTRAP_SERVERS,
                }
            )
        )

    def _load_and_fit(self, recompute_sources: bool = False) -> None:
        """Nạp tập dữ liệu tương tác (tùy chọn đồng bộ từ bảng nguồn trước) và huấn luyện mô hình Cosine CF."""
        if self.data_source == "postgres":
            if not self._tables_ensured:
                ensure_recsys_tables()
                self._tables_ensured = True
            if recompute_sources:
                synced_rows = recompute_interactions_from_sources(user_id=None)
                logger.info("Đã đồng bộ %d bản ghi recsys_interactions từ bảng nguồn PostgreSQL.", synced_rows)
            dataset = load_from_postgres(apply_limits=False)
            # Nếu DB mới khởi tạo chưa có dòng nào, tự động lấy tập CSV làm dữ liệu nền ban đầu
            if dataset.num_users == 0 or dataset.num_songs == 0:
                logger.warning(
                    "Bảng recsys_interactions trên PostgreSQL đang trống. "
                    "Tạm nạp dữ liệu nền từ CSV cục bộ."
                )
                dataset = load_from_csv(apply_limits=True)
        else:
            dataset = load_from_csv(apply_limits=True)

        self.dataset = dataset
        self.model.fit(self.dataset)
        self._events_since_fit = 0
        self._last_fit_ts = time.monotonic()
        logger.info(
            "Đã nạp mô hình thành công: %d users, %d songs (nguồn: %s).",
            self.dataset.num_users,
            self.dataset.num_songs,
            self.data_source,
        )

    def _should_refit(self) -> bool:
        if self.data_source != "postgres" or self._events_since_fit <= 0:
            return False
        elapsed = time.monotonic() - self._last_fit_ts
        return (
            self._events_since_fit >= max(1, RECSYS_REFIT_EVERY_N_EVENTS)
            or elapsed >= max(1, RECSYS_REFIT_INTERVAL_SECONDS)
        )

    def _delivery_report(self, err: Any, msg: Any) -> None:
        if err is not None:
            logger.error("Gửi gợi ý lên Kafka thất bại: %s", err)
        else:
            logger.info(
                "Đã gửi gợi ý tới topic=%s partition=%d offset=%d",
                msg.topic(),
                msg.partition(),
                msg.offset(),
            )

    def _cache_recommendations(self, user_id: str, recs: list[Dict[str, Any]]) -> None:
        """Ghi danh sách song_id vào Redis (VM3) theo key recsys:for_you:<user_id> cho Web đọc."""
        if not self.redis_client:
            return
        cache_key = f"recsys:for_you:{user_id}"
        song_ids = [str(item["song_id"]) for item in recs if item.get("song_id")]
        try:
            self.redis_client.set(cache_key, json.dumps(song_ids), ex=RECSYS_CACHE_TTL)
        except Exception as exc:
            logger.warning("Không thể ghi cache Redis key=%s: %s", cache_key, exc)

    def _publish_recommendations(self, user_id: str, trigger_event: str) -> None:
        cache_k = max(TOP_K, RECSYS_CACHE_TOP_K)
        recs = self.model.recommend(
            user_id=user_id,
            top_k=cache_k,
            exclude_listened=True,
        )
        self._cache_recommendations(user_id, recs)

        payload = {
            "user_id": user_id,
            "trigger_event": trigger_event,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "top_k": TOP_K,
            "recommendations": recs[:TOP_K],
        }
        self.producer.produce(
            topic=KAFKA_TOPIC_RECOMMENDATIONS,
            key=user_id.encode("utf-8"),
            value=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            callback=self._delivery_report,
        )
        self.producer.poll(0)

    def handle_events_batch(self, items: List[Tuple[Dict[str, Any], Optional[str]]]) -> int:
        """
        Xử lý một lô sự kiện theo user (gộp trùng theo user_id trong lô):
        - Kafka chỉ đóng vai trò tín hiệu báo user này vừa thay đổi tương tác.
        - Dữ liệu recsys_interactions được tính lại idempotent trực tiếp từ Like/Rating/ListenHistory.
        - Chỉ refit toàn bộ mô hình theo ngưỡng batch/chu kỳ để tránh bão tính toán.
        """
        pending_users: Dict[str, Tuple[str, bool]] = {}
        for event, topic in items:
            if not isinstance(event, dict):
                continue
            user_id = str(event.get("user_id", "")).strip()
            if not user_id:
                logger.warning("Bỏ qua sự kiện thiếu user_id: %s", event)
                continue
            event_type = str(event.get("event_type") or topic or "song_played").strip().lower()
            prev_event, prev_recompute = pending_users.get(user_id, (event_type, False))
            needs_recompute = prev_recompute or (event_type != "request_recommendations")
            pending_users[user_id] = (event_type or prev_event, needs_recompute)

        if not pending_users:
            return 0

        for uid, (_evt_type, needs_recompute) in pending_users.items():
            if needs_recompute:
                if self.data_source == "postgres":
                    row_count = recompute_interactions_from_sources(user_id=uid)
                    logger.info(
                        "Đã tính lại recsys_interactions idempotent cho user=%s (%d bài hát).",
                        uid,
                        row_count,
                    )
                self._events_since_fit += 1

        if self._should_refit():
            logger.info(
                "Đạt ngưỡng refit (%d sự kiện mới) — đang huấn luyện lại Cosine CF...",
                self._events_since_fit,
            )
            self._load_and_fit(recompute_sources=False)

        for uid, (evt_type, _needs_recompute) in pending_users.items():
            self._publish_recommendations(user_id=uid, trigger_event=evt_type)

        return len(pending_users)

    def handle_event(self, event: Dict[str, Any], topic: Optional[str] = None) -> None:
        """Wrapper xử lý 1 sự kiện đơn lẻ qua pipeline batch idempotent."""
        self.handle_events_batch([(event, topic)])

    def _consume_batch(self) -> list:
        first_msg = self.consumer.poll(timeout=1.0)
        if first_msg is None:
            return []

        batch = [first_msg]
        deadline = time.monotonic() + max(0.05, RECSYS_BATCH_POLL_TIMEOUT)
        while len(batch) < max(1, RECSYS_BATCH_SIZE) and time.monotonic() < deadline:
            next_msg = self.consumer.poll(timeout=0.05)
            if next_msg is None:
                break
            batch.append(next_msg)
        return batch

    def process_message_batch(self, messages: list) -> bool:
        """
        Xử lý danh sách message Kafka an toàn:
        - Message JSON lỗi định dạng được bỏ qua và commit (poison pill).
        - Nếu xử lý thất bại sau MAX retries: KHÔNG commit offset phía sau mà seek lùi về offset lỗi để thử lại, không làm mất sự kiện.
        """
        valid_items: List[Tuple[Dict[str, Any], Optional[str]]] = []
        valid_msgs = []
        malformed_last_msg = None
        first_offset_by_tp: Dict[Tuple[str, int], int] = {}

        for msg in messages:
            if msg.error():
                if msg.error().code() == KafkaError._PARTITION_EOF:
                    continue
                logger.error("Lỗi Kafka Consumer: %s", msg.error())
                continue

            tp_key = (msg.topic(), msg.partition())
            try:
                raw_value = msg.value().decode("utf-8")
                event = json.loads(raw_value)
                if not isinstance(event, dict):
                    raise ValueError("Payload JSON phải là object")
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                logger.warning("Bỏ qua thông điệp JSON không hợp lệ tại %s[%d]@%d: %s", msg.topic(), msg.partition(), msg.offset(), exc)
                if not valid_msgs:
                    malformed_last_msg = msg
                continue

            if tp_key not in first_offset_by_tp:
                first_offset_by_tp[tp_key] = msg.offset()
            valid_items.append((event, msg.topic()))
            valid_msgs.append(msg)

        if not valid_items:
            if malformed_last_msg is not None:
                self.consumer.commit(message=malformed_last_msg, asynchronous=False)
            return True

        attempts = max(1, RECSYS_MAX_EVENT_RETRIES)
        for attempt in range(attempts):
            try:
                self.handle_events_batch(valid_items)
                self.producer.flush(timeout=5.0)
                self.consumer.commit(message=valid_msgs[-1], asynchronous=False)
                return True
            except Exception as exc:
                if attempt + 1 < attempts:
                    backoff = 0.5 * (2 ** attempt)
                    logger.warning(
                        "Xử lý lô %d sự kiện thất bại (lần %d/%d): %s. Thử lại sau %.1fs...",
                        len(valid_items),
                        attempt + 1,
                        attempts,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
                else:
                    logger.exception(
                        "Thất bại sau %d lần thử khi xử lý %d sự kiện — không commit offset và seek lùi để xử lý lại.",
                        attempts,
                        len(valid_items),
                    )

        for (topic_name, partition_id), first_offset in first_offset_by_tp.items():
            try:
                self.consumer.seek(TopicPartition(topic_name, partition_id, first_offset))
            except Exception as seek_exc:
                logger.error("Không thể seek lùi %s[%d] về offset %d: %s", topic_name, partition_id, first_offset, seek_exc)
        return False

    def _touch_health_file(self) -> None:
        try:
            with open(self._health_file, "w", encoding="utf-8") as fh:
                fh.write(str(int(time.time())))
        except OSError:
            pass

    def _remove_health_file(self) -> None:
        try:
            if os.path.exists(self._health_file):
                os.remove(self._health_file)
        except OSError:
            pass

    def stop(self, *_args: Any) -> None:
        logger.info("Nhận tín hiệu dừng worker, đang đóng kết nối an toàn...")
        self.running = False

    def run(self) -> None:
        self._load_and_fit(recompute_sources=True)
        self.consumer.subscribe(self.input_topics)
        self._touch_health_file()
        logger.info(
            "Recommender Worker đang lắng nghe topics %s tại %s...",
            self.input_topics,
            KAFKA_BOOTSTRAP_SERVERS,
        )

        try:
            while self.running:
                self._touch_health_file()
                batch = self._consume_batch()
                if not batch:
                    continue
                ok = self.process_message_batch(batch)
                if not ok and self.running:
                    time.sleep(2.0)
        finally:
            self._remove_health_file()
            self.producer.flush(timeout=5.0)
            self.consumer.close()
            close_db_pool()
            logger.info("Đã dừng Recommender Worker.")


def main() -> None:
    worker = RecommenderWorker()
    signal.signal(signal.SIGINT, worker.stop)
    signal.signal(signal.SIGTERM, worker.stop)
    worker.run()


if __name__ == "__main__":
    main()
