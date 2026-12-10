# services/recommender/tests/test_r5_pipeline.py - Unit tests xác minh R5: tính lại tương tác idempotent từ bảng nguồn và không commit bỏ qua lỗi
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

RECOMMENDER_ROOT = Path(__file__).resolve().parent.parent
if str(RECOMMENDER_ROOT) not in sys.path:
    sys.path.insert(0, str(RECOMMENDER_ROOT))

if "psycopg2" not in sys.modules:
    psycopg2_mod = types.ModuleType("psycopg2")
    psycopg2_mod.Error = Exception
    psycopg2_mod.connect = MagicMock()
    extras_mod = types.ModuleType("psycopg2.extras")
    extras_mod.RealDictCursor = object
    psycopg2_mod.extras = extras_mod
    sys.modules["psycopg2"] = psycopg2_mod
    sys.modules["psycopg2.extras"] = extras_mod

if "confluent_kafka" not in sys.modules:
    kafka_mod = types.ModuleType("confluent_kafka")
    kafka_mod.Consumer = MagicMock
    kafka_mod.Producer = MagicMock
    kafka_mod.KafkaError = types.SimpleNamespace(_PARTITION_EOF=0)
    kafka_mod.TopicPartition = lambda topic, partition, offset=-1: (topic, partition, offset)
    sys.modules["confluent_kafka"] = kafka_mod

if "pandas" not in sys.modules:
    pandas_mod = types.ModuleType("pandas")
    pandas_mod.DataFrame = lambda *args, **kwargs: types.SimpleNamespace(empty=True)
    sys.modules["pandas"] = pandas_mod

try:
    import numpy  # noqa: F401
except ImportError:
    if "numpy" not in sys.modules:
        numpy_mod = types.ModuleType("numpy")
        numpy_mod.ndarray = object
        numpy_mod.float64 = float
        numpy_mod.int64 = int
        numpy_mod.array = lambda *args, **kwargs: []
        numpy_mod.zeros = lambda *args, **kwargs: []
        sys.modules["numpy"] = numpy_mod
    else:
        sys.modules["numpy"].int64 = getattr(sys.modules["numpy"], "int64", int)
        sys.modules["numpy"].array = getattr(sys.modules["numpy"], "array", lambda *args, **kwargs: [])

from recommender import data_prep  # noqa: E402
from recommender import main as rec_main  # noqa: E402


class _FakeKafkaMessage:
    def __init__(self, topic: str, partition: int, offset: int, payload: bytes):
        self._topic = topic
        self._partition = partition
        self._offset = offset
        self._payload = payload

    def error(self):
        return None

    def topic(self):
        return self._topic

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset

    def value(self):
        return self._payload


class R5RecomputeAndWorkerTests(unittest.TestCase):
    def test_recompute_user_interactions_sql_deletes_and_aggregates_from_source_tables(self):
        uid = str(uuid.uuid4())
        fake_cur = MagicMock()
        fake_cur.rowcount = 2
        fake_conn = MagicMock()
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur

        with patch.object(data_prep, "get_db_connection", return_value=fake_conn):
            count = data_prep.recompute_interactions_from_sources(user_id=uid)

        self.assertEqual(count, 2)
        calls = fake_cur.execute.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertIn("DELETE FROM recsys.recsys_interactions WHERE user_id = %s", calls[0][0][0])
        self.assertEqual(calls[0][0][1], (uid,))

        insert_sql, insert_params = calls[1][0]
        self.assertIn("FROM public.music_listen_history", insert_sql)
        self.assertIn("FROM public.music_like", insert_sql)
        self.assertIn("FROM public.music_rating", insert_sql)
        self.assertIn("WHERE user_id = %s::uuid AND score >= %s", insert_sql)
        # Không cộng dồn vào giá trị cũ khi conflict — ghi đè bằng kết quả tính từ bảng nguồn
        self.assertIn("listen_count = EXCLUDED.listen_count", insert_sql)
        self.assertNotIn("recsys_interactions.listen_count + EXCLUDED.listen_count", insert_sql)
        self.assertEqual(insert_params, (uid, data_prep.LIKE_WEIGHT, uid, uid, data_prep.MIN_POSITIVE_RATING))

    def test_recompute_all_preserves_csv_rows_and_cleans_uuid_users(self):
        fake_cur = MagicMock()
        fake_cur.rowcount = 5
        fake_conn = MagicMock()
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur

        with patch.object(data_prep, "get_db_connection", return_value=fake_conn):
            count = data_prep.recompute_interactions_from_sources(user_id=None)

        self.assertEqual(count, 5)
        calls = fake_cur.execute.call_args_list
        self.assertIn("DELETE FROM recsys.recsys_interactions WHERE user_id ~ %s", calls[0][0][0])
        self.assertIn("FROM public.music_rating", calls[1][0][0])

    def test_batch_replay_100_events_recomputes_user_once_and_does_not_refit_each_event(self):
        uid = str(uuid.uuid4())
        worker = rec_main.RecommenderWorker(data_source="postgres")
        worker.consumer = MagicMock()
        worker.producer = MagicMock()
        worker.dataset = types.SimpleNamespace(num_users=10, num_songs=10, user_to_idx={}, idx_to_song=[])
        worker.model = MagicMock()
        worker.model.recommend.return_value = []
        worker._last_fit_ts = rec_main.time.monotonic()

        replay_events = [
            ({"user_id": uid, "song_id": str(uuid.uuid4()), "action": "played"}, "playmood.song.played")
            for _ in range(100)
        ]

        with patch.object(rec_main, "recompute_interactions_from_sources", return_value=3) as mock_recompute, \
             patch.object(worker, "_load_and_fit") as mock_refit:
            processed_users = worker.handle_events_batch(replay_events)

        self.assertEqual(processed_users, 1)
        # 100 event replay của cùng 1 user chỉ kích hoạt đúng 1 lần recompute từ bảng nguồn
        mock_recompute.assert_called_once_with(user_id=uid)
        # Không bị refit bão khi chưa đạt ngưỡng batch/chu kỳ
        mock_refit.assert_not_called()

    def test_failed_batch_does_not_commit_and_seeks_back_to_first_failed_offset(self):
        worker = rec_main.RecommenderWorker(data_source="postgres")
        worker.consumer = MagicMock()
        worker.producer = MagicMock()

        msg1 = _FakeKafkaMessage("playmood.song.liked", 0, 41, json.dumps({"user_id": "u1"}).encode())
        msg2 = _FakeKafkaMessage("playmood.song.liked", 0, 42, json.dumps({"user_id": "u2"}).encode())

        with patch.object(rec_main, "RECSYS_MAX_EVENT_RETRIES", 2), \
             patch.object(rec_main.time, "sleep"), \
             patch.object(worker, "handle_events_batch", side_effect=RuntimeError("Postgres temporary down")):
            ok = worker.process_message_batch([msg1, msg2])

        self.assertFalse(ok)
        worker.consumer.commit.assert_not_called()
        worker.consumer.seek.assert_called_once()
        seek_tp = worker.consumer.seek.call_args[0][0]
        # Kiểm tra đã seek về đúng offset đầu batch (41), không nhảy qua msg1
        self.assertEqual(seek_tp, ("playmood.song.liked", 0, 41))

    def test_build_kafka_client_config_supports_sasl_and_plaintext(self):
        import recommender.config as rec_cfg

        with patch.object(rec_cfg, "KAFKA_SECURITY_PROTOCOL", ""), \
             patch.object(rec_cfg, "KAFKA_SASL_USERNAME", ""), \
             patch.object(rec_cfg, "KAFKA_SASL_PASSWORD", ""), \
             patch.object(rec_cfg, "KAFKA_SSL_CA_LOCATION", ""):
            plain = rec_cfg.build_kafka_client_config({"bootstrap.servers": "192.168.1.40:9092"})
            self.assertNotIn("security.protocol", plain)

        with patch.object(rec_cfg, "KAFKA_SECURITY_PROTOCOL", "SASL_SSL"), \
             patch.object(rec_cfg, "KAFKA_SASL_MECHANISM", "SCRAM-SHA-256"), \
             patch.object(rec_cfg, "KAFKA_SASL_USERNAME", "rec_u"), \
             patch.object(rec_cfg, "KAFKA_SASL_PASSWORD", "rec_p"), \
             patch.object(rec_cfg, "KAFKA_SSL_CA_LOCATION", "/etc/kafka/ca.crt"):
            sasl = rec_cfg.build_kafka_client_config({"bootstrap.servers": "192.168.1.40:9092"})
            self.assertEqual(sasl["security.protocol"], "SASL_SSL")
            self.assertEqual(sasl["sasl.mechanism"], "SCRAM-SHA-256")
            self.assertEqual(sasl["sasl.username"], "rec_u")
            self.assertEqual(sasl["ssl.ca.location"], "/etc/kafka/ca.crt")


if __name__ == "__main__":
    unittest.main()
