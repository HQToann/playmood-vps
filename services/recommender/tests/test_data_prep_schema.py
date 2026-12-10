# services/recommender/tests/test_data_prep_schema.py - Unit tests xác minh recommender dùng schema recsys riêng và chỉ đọc cột cần thiết (S2)
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

RECOMMENDER_ROOT = Path(__file__).resolve().parent.parent
if str(RECOMMENDER_ROOT) not in sys.path:
    sys.path.insert(0, str(RECOMMENDER_ROOT))

# Stub tối thiểu nếu môi trường host chưa cài sẵn pandas/psycopg2
if "psycopg2" not in sys.modules:
    psycopg2_mod = types.ModuleType("psycopg2")
    psycopg2_mod.Error = Exception
    psycopg2_mod.connect = MagicMock()
    extras_mod = types.ModuleType("psycopg2.extras")
    extras_mod.RealDictCursor = object
    psycopg2_mod.extras = extras_mod
    sys.modules["psycopg2"] = psycopg2_mod
    sys.modules["psycopg2.extras"] = extras_mod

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
        numpy_mod.zeros = lambda *args, **kwargs: []
        sys.modules["numpy"] = numpy_mod

from recommender import data_prep


class RecsysSchemaIsolationTests(unittest.TestCase):
    def test_get_recsys_interactions_table_defaults_to_recsys_schema(self):
        with patch.object(data_prep, "DB_SCHEMA", "recsys"):
            self.assertEqual(data_prep._get_recsys_interactions_table(), "recsys.recsys_interactions")

    def test_get_recsys_interactions_table_rejects_sql_injection(self):
        with patch.object(data_prep, "DB_SCHEMA", "recsys; DROP TABLE accounts_user;--"):
            with self.assertRaises(ValueError):
                data_prep._get_recsys_interactions_table()

    def test_ensure_and_upsert_target_recsys_schema(self):
        fake_cur = MagicMock()
        fake_cur.fetchone.return_value = (3,)
        fake_conn = MagicMock()
        fake_conn.__enter__.return_value = fake_conn
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur

        with patch.object(data_prep.psycopg2, "connect", return_value=fake_conn):
            data_prep.ensure_recsys_tables()
            create_sql = fake_cur.execute.call_args[0][0]
            self.assertIn("CREATE TABLE IF NOT EXISTS recsys.recsys_interactions", create_sql)

            total = data_prep.upsert_listen_event("u1", "s1", increment=2)
            self.assertEqual(total, 3)
            upsert_sql = fake_cur.execute.call_args[0][0]
            self.assertIn("INSERT INTO recsys.recsys_interactions", upsert_sql)

    def test_load_from_postgres_queries_recsys_schema_and_minimal_public_columns(self):
        fake_cur = MagicMock()
        fake_cur.fetchall.side_effect = [[], []]
        fake_conn = MagicMock()
        fake_conn.cursor.return_value.__enter__.return_value = fake_cur

        with patch.object(data_prep, "get_db_connection", return_value=fake_conn):
            data_prep.load_from_postgres()

        executed_sqls = [call[0][0] for call in fake_cur.execute.call_args_list]
        self.assertIn("FROM recsys.recsys_interactions", executed_sqls[0])
        self.assertIn("FROM public.music_song s", executed_sqls[1])
        self.assertIn("LEFT JOIN public.accounts_user u ON s.artist_id = u.id", executed_sqls[1])
        # Đảm bảo không đọc cột nhạy cảm như password hay email
        self.assertNotIn("password", executed_sqls[1].lower())
        self.assertNotIn("email", executed_sqls[1].lower())


if __name__ == "__main__":
    unittest.main()
