# services/recommender/tests/test_p1_performance.py - Unit tests xác minh P1: không cấp phát ma trận U×U, SimpleConnectionPool và bỏ DDL khi refit
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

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

try:
    import pandas  # noqa: F401
except ImportError:
    if "pandas" not in sys.modules:
        pandas_mod = types.ModuleType("pandas")
        pandas_mod.DataFrame = lambda *args, **kwargs: types.SimpleNamespace(empty=True)
        sys.modules["pandas"] = pandas_mod

from recommender.cosine_cf import CosineCFRecommender  # noqa: E402
from recommender.data_prep import InteractionDataset  # noqa: E402
from recommender import data_prep  # noqa: E402
from recommender import main as rec_main  # noqa: E402


class P1MemoryAndPoolingTests(unittest.TestCase):
    def test_cosine_cf_on_demand_matches_dense_cosine_without_uxu_allocation(self):
        matrix = np.array([
            [5.0, 2.0, 0.0, 0.0],
            [4.0, 3.0, 2.0, 0.0],
            [0.0, 1.0, 5.0, 4.0],
            [0.0, 0.0, 0.0, 0.0],
        ], dtype=np.float64)
        ds = InteractionDataset(
            matrix=matrix,
            user_to_idx={"u0": 0, "u1": 1, "u2": 2, "u3": 3},
            idx_to_user=["u0", "u1", "u2", "u3"],
            song_to_idx={"s0": 0, "s1": 1, "s2": 2, "s3": 3},
            idx_to_song=["s0", "s1", "s2", "s3"],
        )

        model = CosineCFRecommender(k_neighbors=2, use_log=True).fit(ds)
        # Không lưu ma trận U x U dày đặc
        self.assertEqual(model.similarity_matrix.size, 0)
        self.assertEqual(model.normalized_matrix.dtype, np.float32)

        scores = model.predict_scores("u0")
        self.assertIsNotNone(scores)

        # Kiểm chứng kết quả khớp với công thức ma trận Cosine CF cổ điển
        w = np.log1p(matrix)
        norms = np.linalg.norm(w, axis=1, keepdims=True)
        norm_w = w / np.where(norms == 0.0, 1.0, norms)
        dense_sim = norm_w @ norm_w.T
        np.fill_diagonal(dense_sim, 0.0)
        expected = dense_sim[0] @ w
        np.testing.assert_allclose(scores, expected, rtol=1e-5, atol=1e-5)

        # User không có tương tác nào -> trả None để fallback popularity
        self.assertIsNone(model.predict_scores("u3"))

    def test_20k_users_does_not_allocate_uxu_matrix(self):
        rng = np.random.default_rng(42)
        num_users, num_songs = 20000, 60
        matrix = rng.integers(0, 4, size=(num_users, num_songs)).astype(np.float32)
        idx_to_user = [f"u{i}" for i in range(num_users)]
        idx_to_song = [f"s{j}" for j in range(num_songs)]
        ds = InteractionDataset(
            matrix=matrix,
            user_to_idx={uid: i for i, uid in enumerate(idx_to_user)},
            idx_to_user=idx_to_user,
            song_to_idx={sid: j for j, sid in enumerate(idx_to_song)},
            idx_to_song=idx_to_song,
        )

        model = CosineCFRecommender(k_neighbors=20, use_log=True).fit(ds)
        self.assertEqual(model.similarity_matrix.size, 0)
        recs = model.recommend("u0", top_k=5, exclude_listened=True)
        self.assertTrue(len(recs) <= 5)

    def test_borrow_db_connection_uses_simple_connection_pool(self):
        fake_conn = MagicMock(closed=0)
        fake_pool = MagicMock()
        fake_pool.getconn.return_value = fake_conn

        with patch.object(data_prep, "psycopg2_pool", types.SimpleNamespace(SimpleConnectionPool=MagicMock(return_value=fake_pool))), \
             patch.object(data_prep, "_db_pool", None), \
             patch.object(data_prep.psycopg2, "connect", new=lambda *a, **k: None):
            with data_prep.borrow_db_connection() as conn:
                self.assertIs(conn, fake_conn)
            fake_pool.getconn.assert_called_once()
            fake_pool.putconn.assert_called_once_with(fake_conn, close=False)

            data_prep.close_db_pool()
            fake_pool.closeall.assert_called_once()

    def test_ensure_recsys_tables_called_only_once_across_multiple_refits(self):
        worker = rec_main.RecommenderWorker(data_source="postgres")
        empty_ds = InteractionDataset(
            matrix=np.zeros((0, 0), dtype=np.float32),
            user_to_idx={},
            idx_to_user=[],
            song_to_idx={},
            idx_to_song=[],
        )

        with patch.object(rec_main, "ensure_recsys_tables") as mock_ddl, \
             patch.object(rec_main, "load_from_postgres", return_value=empty_ds), \
             patch.object(rec_main, "load_from_csv", return_value=empty_ds):
            worker._load_and_fit(recompute_sources=False)
            worker._load_and_fit(recompute_sources=False)

        mock_ddl.assert_called_once()


if __name__ == "__main__":
    unittest.main()
