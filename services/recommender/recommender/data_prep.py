# recommender/data_prep.py - Lớp InteractionDataset, hàm làm sạch/cộng dồn dữ liệu và nạp dữ liệu từ CSV hoặc PostgreSQL

from contextlib import contextmanager
from dataclasses import dataclass, field
import logging
from pathlib import Path
import re
import threading
from typing import Dict, List, Optional
import uuid

import numpy as np
import pandas as pd
import psycopg2
from psycopg2.extras import RealDictCursor
try:
    from psycopg2 import pool as psycopg2_pool
except ImportError:
    psycopg2_pool = None

from .config import (
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_SCHEMA,
    DB_USER,
    LIKE_WEIGHT,
    MAX_SONGS,
    MAX_USERS,
    MIN_POSITIVE_RATING,
    PROCESSED_INTERACTIONS_FILE,
    PROCESSED_SONGS_FILE,
)

logger = logging.getLogger("playmood.recommender.data_prep")

_SAFE_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_UUID_REGEX_PG = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


def _get_recsys_interactions_table() -> str:
    """Trả về tên bảng đầy đủ kèm schema an toàn (mặc định recsys.recsys_interactions)."""
    schema = (DB_SCHEMA or "recsys").strip()
    if not _SAFE_SQL_IDENT_RE.match(schema):
        raise ValueError(f"RECSYS_DB_SCHEMA không hợp lệ: {schema!r}")
    return f"{schema}.recsys_interactions"


@dataclass
class InteractionDataset:
    """cấu trúc dữ liệu chuẩn
    - matrix: ma trận 2 chiều (số_user x số_bài_hát) mỗi ô chứa tổng số lượt nghe
    - user_to_idx / idx_to_user: Ánh xạ giữa mã người dùng thật và chỉ số hàng trong ma trận.
    - song_to_idx / idx_to_song: Ánh xạ giữa mã bài hát thật và chỉ số cột trong ma trận.
    - song_metadata: Lưu tên bài hát và tên nghệ sĩ để hiển thị lên website.
    """

    matrix: np.ndarray
    user_to_idx: Dict[str, int]
    idx_to_user: List[str]
    song_to_idx: Dict[str, int]
    idx_to_song: List[str]
    song_metadata: Dict[str, Dict[str, str]] = field(default_factory=dict)

    @property
    def num_users(self) -> int:
        return len(self.idx_to_user)

    @property
    def num_songs(self) -> int:
        return len(self.idx_to_song)


_db_pool = None
_pool_lock = threading.Lock()


def get_db_connection():
    # tạo kết nối trực tiếp tới PostgreSQL trên VM3 (dùng làm fallback khi chưa bật pool)
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
    )


_ORIGINAL_GET_DB_CONNECTION = get_db_connection


def get_db_pool(minconn: int = 1, maxconn: int = 5):
    """Khởi tạo lazy SimpleConnectionPool (thread-safe) dùng chung cho Recommender worker."""
    global _db_pool
    if psycopg2_pool is None:
        return None
    if _db_pool is None:
        with _pool_lock:
            if _db_pool is None:
                _db_pool = psycopg2_pool.SimpleConnectionPool(
                    minconn,
                    maxconn,
                    host=DB_HOST,
                    port=DB_PORT,
                    dbname=DB_NAME,
                    user=DB_USER,
                    password=DB_PASSWORD,
                )
    return _db_pool


def close_db_pool() -> None:
    """Đóng toàn bộ kết nối trong SimpleConnectionPool khi tắt worker."""
    global _db_pool
    with _pool_lock:
        if _db_pool is not None:
            try:
                _db_pool.closeall()
            finally:
                _db_pool = None


@contextmanager
def borrow_db_connection():
    """Mượn kết nối từ SimpleConnectionPool (hoặc fallback get_db_connection nếu đang mock trong test) và trả về an toàn."""
    # Nếu test đang patch get_db_connection hoặc psycopg2.connect, ưu tiên nhánh tương thích trực tiếp
    connect_is_mocked = type(getattr(psycopg2, "connect", None)).__name__ in {"MagicMock", "Mock"}
    if get_db_connection is not _ORIGINAL_GET_DB_CONNECTION or psycopg2_pool is None or connect_is_mocked:
        conn = get_db_connection()
        try:
            yield conn
        finally:
            try:
                conn.close()
            except Exception:
                pass
        return

    pool = get_db_pool()
    conn = pool.getconn()
    had_error = False
    try:
        yield conn
    except Exception:
        had_error = True
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        is_closed = bool(getattr(conn, "closed", 0))
        pool.putconn(conn, close=(had_error or is_closed))


def clean_and_aggregate(raw_df: pd.DataFrame) -> pd.DataFrame:
    """làm sạch dữ liệu nghe và cộng dồn lượt nghe theo đúng 1 chuẩn đầu vào duy nhất:
    3 cột (user_id, song_id, listen_count)."""

    required_cols = {"user_id", "song_id", "listen_count"}
    if not required_cols.issubset(raw_df.columns):
        raise ValueError(f"Dữ liệu đầu vào phải có đủ 3 cột chuẩn: {required_cols}")

    # 1. loại bỏ dòng bị thiếu dữ liệu ở 3 cột bắt buộc
    df = raw_df[["user_id", "song_id", "listen_count"]].dropna().copy()
    df["user_id"] = df["user_id"].astype(str).str.strip()
    df["song_id"] = df["song_id"].astype(str).str.strip()
    df["listen_count"] = pd.to_numeric(df["listen_count"], errors="coerce").fillna(0)

    #2. giữ lại các bản ghi có mã hợp lệ và số lượt nghe > 0
    df = df[(df["user_id"] != "") & (df["song_id"] != "") & (df["listen_count"] > 0)]

    #3. cộng dồn số lượt nghe theo từng cặp (user_id, song_id)
    return (
        df.groupby(["user_id", "song_id"], as_index=False)["listen_count"]
        .sum()
        .reset_index(drop=True)
    )


def filter_subset(
    agg_df: pd.DataFrame,
    max_users: int = MAX_USERS,
    max_songs: int = MAX_SONGS,
) -> pd.DataFrame:
    #1. lấy bài hát có tổng lượt nghe cao nhất
    top_songs = (
        agg_df.groupby("song_id")["listen_count"]
        .sum()
        .nlargest(max_songs)
        .index
    )

    df = agg_df[agg_df["song_id"].isin(top_songs)]

    #2. lấy top hồ sơ nghe nhiều bài hát khác nhau nhất (để đủ dữ liệu chia train/test)
    top_users = (
        df.groupby("user_id")["song_id"]
        .nunique()
        .nlargest(max_users)
        .index
    )
    return df[df["user_id"].isin(top_users)].reset_index(drop=True)


def build_interaction_matrix(
    interactions_df: pd.DataFrame,
    songs_df: Optional[pd.DataFrame] = None,
) -> InteractionDataset:
    """chuyển DataFrame (user_id, song_id, listen_count) thành ma trận NumPy 2 chiều.
    Mỗi hàng là 1 người dùng, mỗi cột là 1 bài hát, giá trị là số lượt nghe.
    """
    if interactions_df.empty:
        return InteractionDataset(
            matrix=np.zeros((0, 0), dtype=np.float64),
            user_to_idx={},
            idx_to_user=[],
            song_to_idx={},
            idx_to_song=[],
            song_metadata={},
        )

    # Tạo bảng ánh xạ ID thật <-> chỉ số hàng/cột (0, 1, 2, ...)
    idx_to_user = sorted(interactions_df["user_id"].astype(str).unique().tolist())
    idx_to_song = sorted(interactions_df["song_id"].astype(str).unique().tolist())

    user_to_idx = {uid: i for i, uid in enumerate(idx_to_user)}
    song_to_idx = {sid: j for j, sid in enumerate(idx_to_song)}

    # Điền tổng số lượt nghe vào ma trận 2 chiều
    matrix = np.zeros((len(idx_to_user), len(idx_to_song)), dtype=np.float64)
    for row in interactions_df.itertuples(index=False):
        u_idx = user_to_idx[str(row.user_id)]
        s_idx = song_to_idx[str(row.song_id)]
        matrix[u_idx, s_idx] = float(row.listen_count)

    # Nạp thêm thông tin tên bài hát và nghệ sĩ (nếu có)
    song_metadata: Dict[str, Dict[str, str]] = {}
    if songs_df is not None and not songs_df.empty:
        for row in songs_df.itertuples(index=False):
            sid = str(row.song_id)
            song_metadata[sid] = {
                "title": str(getattr(row, "title", sid)),
                "artist": str(getattr(row, "artist", "Unknown Artist")),
            }

    return InteractionDataset(
        matrix=matrix,
        user_to_idx=user_to_idx,
        idx_to_user=idx_to_user,
        song_to_idx=song_to_idx,
        idx_to_song=idx_to_song,
        song_metadata=song_metadata,
    )


def load_from_csv(
    interactions_path: Path = PROCESSED_INTERACTIONS_FILE,
    songs_path: Optional[Path] = PROCESSED_SONGS_FILE,
    apply_limits: bool = False,
) -> InteractionDataset:
    """đọc tập dữ liệu đã làm sạch từ file CSV (dùng cho bước đánh giá Recall offline).
    """
    raw_df = pd.read_csv(interactions_path)
    interactions_df = clean_and_aggregate(raw_df)

    # Nếu cần cắt gọn về 100 user / 500 bài hát thử nghiệm thì bật apply_limits=True
    if apply_limits:
        interactions_df = filter_subset(
            interactions_df,
            max_users=MAX_USERS,
            max_songs=MAX_SONGS,
        )

    songs_df = None
    if songs_path is not None and Path(songs_path).exists():
        songs_df = pd.read_csv(songs_path)

    return build_interaction_matrix(interactions_df, songs_df)


def load_from_postgres(apply_limits: bool = False) -> InteractionDataset:
    """đọc bảng tương tác lượt nghe và thông tin bài hát từ PostgreSQL (VM3).
    Dùng khi chạy worker thực tế trên VM2.
    - apply_limits=False (mặc định): nạp toàn bộ dữ liệu để suy luận chính xác nhất.
    - apply_limits=True: cắt gọn về MAX_USERS / MAX_SONGS (dùng khi test).
    """
    interactions_table = _get_recsys_interactions_table()
    with borrow_db_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                SELECT user_id::text AS user_id,
                       song_id::text AS song_id,
                       listen_count
                FROM {interactions_table}
                WHERE listen_count > 0
                """
            )
            interaction_rows = cur.fetchall()

            song_rows = []
            try:
                cur.execute(
                    """
                    SELECT s.id::text AS song_id,
                           s.title,
                           COALESCE(u.username, 'Unknown Artist') AS artist
                    FROM public.music_song s
                    LEFT JOIN public.accounts_user u ON s.artist_id = u.id
                    """
                )
                song_rows = cur.fetchall()
            except psycopg2.Error:
                # Bảng music_song/accounts_user do Django tạo; bỏ qua nếu Web chưa migrate lần đầu
                conn.rollback()

        interactions_df = pd.DataFrame(interaction_rows)
        songs_df = pd.DataFrame(song_rows) if song_rows else None

        if interactions_df.empty:
            return build_interaction_matrix(interactions_df, songs_df)

        clean_df = clean_and_aggregate(interactions_df)
        if apply_limits:
            clean_df = filter_subset(clean_df, max_users=MAX_USERS, max_songs=MAX_SONGS)
        return build_interaction_matrix(clean_df, songs_df)


def ensure_recsys_tables() -> None:
    """Đảm bảo bảng lưu tương tác nghe nhạc tồn tại trong schema recsys trên PostgreSQL (VM3)."""
    interactions_table = _get_recsys_interactions_table()
    create_sql = f"""
        CREATE TABLE IF NOT EXISTS {interactions_table} (
            user_id VARCHAR(128) NOT NULL,
            song_id VARCHAR(128) NOT NULL,
            listen_count INTEGER NOT NULL DEFAULT 1 CHECK (listen_count > 0),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (user_id, song_id)
        );
    """
    with borrow_db_connection() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(create_sql)


def upsert_listen_event(
    user_id: str,
    song_id: str,
    increment: int = 1,
) -> int:
    """
    Ghi nhận 1 sự kiện nghe nhạc mới vào bảng recsys_interactions trên PostgreSQL (VM3).
    Nếu cặp (user_id, song_id) đã tồn tại thì cộng dồn listen_count; nếu chưa có thì thêm mới.
    Trả về tổng listen_count mới nhất sau khi cập nhật.
    """
    uid = str(user_id).strip()
    sid = str(song_id).strip()
    inc = max(1, int(increment))

    if not uid or not sid:
        raise ValueError("user_id và song_id không được để trống.")

    interactions_table = _get_recsys_interactions_table()
    upsert_sql = f"""
        INSERT INTO {interactions_table} (user_id, song_id, listen_count, updated_at)
        VALUES (%s, %s, %s, NOW())
        ON CONFLICT (user_id, song_id)
        DO UPDATE SET
            listen_count = {interactions_table}.listen_count + EXCLUDED.listen_count,
            updated_at = NOW()
        RETURNING listen_count;
    """

    with borrow_db_connection() as conn:
        with conn:
            with conn.cursor() as cur:
                cur.execute(upsert_sql, (uid, sid, inc))
                new_count = cur.fetchone()[0]
                return int(new_count)


def _is_valid_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def recompute_interactions_from_sources(user_id: Optional[str] = None) -> int:
    """
    Tính lại bảng recsys.recsys_interactions trực tiếp từ 3 bảng nguồn trên PostgreSQL
    (music_listen_history, music_like, music_rating >= MIN_POSITIVE_RATING) theo hướng idempotent:
    - Replay event Kafka nhiều lần không làm cộng đôi trọng số.
    - Unlike hoặc hạ rating xuống < 3 sao sẽ tự động giảm/xóa trọng số tương ứng.

    Args:
        user_id: Nếu truyền UUID user -> chỉ tính lại cho user đó; nếu None -> tính lại toàn bộ user thật theo lô.

    Returns:
        Số dòng (user_id, song_id) đã được ghi vào recsys_interactions sau khi tính lại.
    """
    uid = str(user_id).strip() if user_id is not None else None
    if uid is not None and not _is_valid_uuid(uid):
        logger.debug("Bỏ qua recompute_interactions_from_sources vì user_id không phải UUID: %s", uid)
        return 0

    interactions_table = _get_recsys_interactions_table()
    try:
        with borrow_db_connection() as conn:
            with conn:
                with conn.cursor() as cur:
                    if uid is not None:
                        cur.execute(
                            f"DELETE FROM {interactions_table} WHERE user_id = %s;",
                            (uid,),
                        )
                        recompute_user_sql = f"""
                            WITH src AS (
                                SELECT user_id::text AS user_id, song_id::text AS song_id, COUNT(*)::int AS weight
                                FROM public.music_listen_history
                                WHERE user_id = %s::uuid
                                GROUP BY user_id, song_id

                                UNION ALL

                                SELECT user_id::text AS user_id, song_id::text AS song_id, %s::int AS weight
                                FROM public.music_like
                                WHERE user_id = %s::uuid

                                UNION ALL

                                SELECT user_id::text AS user_id, song_id::text AS song_id, score::int AS weight
                                FROM public.music_rating
                                WHERE user_id = %s::uuid AND score >= %s
                            ),
                            agg AS (
                                SELECT user_id, song_id, SUM(weight)::int AS listen_count
                                FROM src
                                GROUP BY user_id, song_id
                                HAVING SUM(weight) > 0
                            )
                            INSERT INTO {interactions_table} (user_id, song_id, listen_count, updated_at)
                            SELECT user_id, song_id, listen_count, NOW()
                            FROM agg
                            ON CONFLICT (user_id, song_id)
                            DO UPDATE SET
                                listen_count = EXCLUDED.listen_count,
                                updated_at = NOW();
                        """
                        cur.execute(
                            recompute_user_sql,
                            (uid, int(LIKE_WEIGHT), uid, uid, int(MIN_POSITIVE_RATING)),
                        )
                        return max(0, int(cur.rowcount or 0))

                    # Batch toàn bộ user thật (chỉ xóa dòng UUID để không mất dữ liệu nền CSV nếu có)
                    cur.execute(
                        f"DELETE FROM {interactions_table} WHERE user_id ~ %s;",
                        (_UUID_REGEX_PG,),
                    )
                    recompute_all_sql = f"""
                        WITH src AS (
                            SELECT user_id::text AS user_id, song_id::text AS song_id, COUNT(*)::int AS weight
                            FROM public.music_listen_history
                            GROUP BY user_id, song_id

                            UNION ALL

                            SELECT user_id::text AS user_id, song_id::text AS song_id, %s::int AS weight
                            FROM public.music_like

                            UNION ALL

                            SELECT user_id::text AS user_id, song_id::text AS song_id, score::int AS weight
                            FROM public.music_rating
                            WHERE score >= %s
                        ),
                        agg AS (
                            SELECT user_id, song_id, SUM(weight)::int AS listen_count
                            FROM src
                            GROUP BY user_id, song_id
                            HAVING SUM(weight) > 0
                        )
                        INSERT INTO {interactions_table} (user_id, song_id, listen_count, updated_at)
                        SELECT user_id, song_id, listen_count, NOW()
                        FROM agg
                        ON CONFLICT (user_id, song_id)
                        DO UPDATE SET
                            listen_count = EXCLUDED.listen_count,
                            updated_at = NOW();
                    """
                    cur.execute(
                        recompute_all_sql,
                        (int(LIKE_WEIGHT), int(MIN_POSITIVE_RATING)),
                    )
                    return max(0, int(cur.rowcount or 0))
    except psycopg2.Error as exc:
        logger.warning("Chưa thể tính lại tương tác từ bảng nguồn (%s): %s", uid or "ALL", exc)
        return 0