# recommendations/selectors.py - Tầng đọc gợi ý bài hát hybrid (đọc cache Redis từ VM2, content-based & collaborative filtering)
"""
recommendations/selectors.py

Tầng truy vấn (chỉ đọc) cho app recommendations.

Chiến lược Hybrid:
    1. Content-based:   dựa trên "gu nghe" của user (genre + artist đã
                         like/rate/nghe nhiều) để chấm điểm bài hát mới.
    2. Collaborative:   tìm những user có gu nghe giống mình (cosine
                         similarity trên vector tương tác), rồi gợi ý những
                         bài họ thích mà mình chưa nghe.
    3. Popularity:      play_count / trending, dùng làm tín hiệu phụ và để
                         lấp đầy khi 2 nguồn trên chưa đủ dữ liệu.

Cold-start (user mới, chưa có tương tác nào) -> fallback về trending.

Toàn bộ hàm ở đây chỉ ĐỌC dữ liệu, không ghi. Không import trực tiếp trong
views.py — views chỉ gọi qua các hàm public bên dưới.
"""

import logging
import math
import uuid

from django.core.cache import cache
from django.db.models import Count, Q, Sum

logger = logging.getLogger(__name__)

from music.models import Song, Genre, Like, Rating, ListenHistory
from music.exceptions import SongNotFound
from accounts.models import BlockList, User
from playlists.models import Playlist
from recommendations.models import RecommendationDismissal
from music_platform.recsys_cache_sync import get_cached_recommendations

# Trọng số các loại tương tác khi tính vector "mức độ quan tâm" của user
LIKE_WEIGHT = 3.0
LISTEN_WEIGHT = 1.0
LISTEN_CAP = 5  # tối đa 5 lượt nghe được tính cho 1 bài, tránh 1 bài lấn át cả vector

# Trọng số kết hợp 3 nguồn tín hiệu trong hybrid score, tổng = 1.0
ALPHA_CONTENT = 0.4
BETA_COLLAB = 0.4
GAMMA_POPULARITY = 0.2

# Số user tương tự tối đa được xét khi tính collaborative filtering
SIMILAR_USER_CANDIDATE_LIMIT = 200
SIMILAR_USER_TOP_K = 25
CONTENT_CANDIDATE_LIMIT = 500
POPULARITY_CANDIDATE_LIMIT = 200
HYBRID_FALLBACK_CACHE_TTL = 300  # Cache kết quả fallback Hybrid 5 phút


def _parse_valid_uuid_str(value) -> str | None:
    """Chuẩn hóa UUID hợp lệ sang str; trả None nếu ID không phải UUID (ví dụ 'S0001' từ CSV)."""
    if value is None:
        return None
    try:
        return str(uuid.UUID(str(value).strip()))
    except (ValueError, TypeError, AttributeError):
        return None


def _get_blocked_user_ids(user_id) -> set:
    """Lấy tập ID người dùng bị chặn ở cả 2 chiều (chặn mình và mình chặn)."""
    if not user_id:
        return set()
    blocked_ids = set()
    rows = BlockList.objects.filter(
        Q(blocked_id=user_id) | Q(blocker_id=user_id)
    ).values_list('blocker_id', 'blocked_id')
    uid_str = str(user_id)
    for blocker_id, target_id in rows:
        if str(blocker_id) != uid_str:
            blocked_ids.add(blocker_id)
        if str(target_id) != uid_str:
            blocked_ids.add(target_id)
    return blocked_ids


def _get_user_behavior_bundle(user_id) -> tuple[dict, set, dict, set, set]:
    """Đọc vector tương tác, tập song_id loại trừ, ratings_map, liked_ids và dismissed_ids."""
    weights = {}
    liked_ids = set(Like.objects.filter(user_id=user_id).values_list('song_id', flat=True))
    for song_id in liked_ids:
        weights[song_id] = weights.get(song_id, 0) + LIKE_WEIGHT

    ratings_map = {}
    for song_id, score in Rating.objects.filter(user_id=user_id).values_list('song_id', 'score'):
        ratings_map[song_id] = score
        weights[song_id] = weights.get(song_id, 0) + score

    listen_rows = (
        ListenHistory.objects.filter(user_id=user_id)
        .values('song_id')
        .annotate(cnt=Count('id'))
    )
    listened_ids = set()
    for row in listen_rows:
        sid = row['song_id']
        listened_ids.add(sid)
        capped = min(row['cnt'], LISTEN_CAP)
        weights[sid] = weights.get(sid, 0) + capped * LISTEN_WEIGHT

    dismissed_ids = set(
        RecommendationDismissal.objects.filter(user_id=user_id).values_list('song_id', flat=True)
    )
    return weights, (listened_ids | liked_ids | dismissed_ids), ratings_map, liked_ids, dismissed_ids


# Vector tương tác & gu nghe

def _get_interaction_vector(user_id) -> dict:
    """
    Trả về {song_id: weight} thể hiện mức độ quan tâm của 1 user với từng
    bài hát, gộp từ Like (3đ), Rating (1-5đ theo số sao) và ListenHistory
    (1đ/lượt nghe, tối đa 5 lượt/bài).
    """
    weights, _, _, _, _ = _get_user_behavior_bundle(user_id)
    return weights


def _taste_profile(interaction_vector: dict) -> dict:
    """
    Quy đổi vector tương tác theo bài hát -> "gu nghe" theo genre/artist.

    Returns:
        {'genre': {genre_id: weight}, 'artist': {artist_id: weight}}
    """
    if not interaction_vector:
        return {'genre': {}, 'artist': {}}

    songs = Song.objects.filter(id__in=interaction_vector.keys()).values(
        'id', 'genre_id', 'artist_id'
    )

    genre_weights, artist_weights = {}, {}
    for s in songs:
        w = interaction_vector.get(s['id'], 0)
        if s['genre_id']:
            genre_weights[s['genre_id']] = genre_weights.get(s['genre_id'], 0) + w
        artist_weights[s['artist_id']] = artist_weights.get(s['artist_id'], 0) + w

    return {'genre': genre_weights, 'artist': artist_weights}


def _excluded_song_ids(user_id) -> set:
    """Bài hát cần loại khỏi gợi ý: đã nghe, đã like, đã gạt bỏ (dismiss)."""
    listened = set(ListenHistory.objects.filter(user_id=user_id).values_list('song_id', flat=True))
    liked = set(Like.objects.filter(user_id=user_id).values_list('song_id', flat=True))
    dismissed = set(
        RecommendationDismissal.objects.filter(user_id=user_id).values_list('song_id', flat=True)
    )
    return listened | liked | dismissed


def _normalize(scores: dict) -> dict:
    """Đưa score về [0, 1] theo giá trị lớn nhất, để 3 nguồn cộng được với nhau."""
    if not scores:
        return {}
    max_val = max(scores.values())
    if max_val <= 0:
        return {k: 0.0 for k in scores}
    return {k: v / max_val for k, v in scores.items()}


# Content-based

def _content_scores(taste: dict, candidate_qs) -> dict:
    """Chấm điểm bài hát dựa trên mức trùng khớp genre/artist với gu nghe (lọc trực tiếp qua SQL thay vì quét full catalog)."""
    genre_w = taste['genre']
    artist_w = taste['artist']
    if not genre_w and not artist_w:
        return {}

    match_filter = Q()
    if genre_w:
        match_filter |= Q(genre_id__in=genre_w.keys())
    if artist_w:
        match_filter |= Q(artist_id__in=artist_w.keys())

    matched_qs = (
        candidate_qs.filter(match_filter)
        .order_by('-is_trending', '-play_count')
        .values_list('id', 'genre_id', 'artist_id')[:CONTENT_CANDIDATE_LIMIT]
    )

    scores = {}
    for song_id, genre_id, artist_id in matched_qs:
        score = 0.0
        if genre_id and genre_id in genre_w:
            score += genre_w[genre_id]
        if artist_id in artist_w:
            # nghệ sĩ trọng số thấp hơn thể loại: thích thể loại thì đổi gu dễ hơn thích 1 nghệ sĩ cụ thể
            score += artist_w[artist_id] * 0.5
        if score > 0:
            scores[song_id] = score
    return scores


# Collaborative filtering (user-based)

def _cosine_similarity(vec_a: dict, vec_b: dict) -> float:
    common = set(vec_a) & set(vec_b)
    if not common:
        return 0.0
    dot = sum(vec_a[k] * vec_b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def _find_similar_users(user_id, my_vector: dict) -> list:
    """
    Tìm user khác từng tương tác (like/rate/nghe) chung ít nhất 1 bài hát
    với target user, xếp hạng theo cosine similarity trên vector tương tác.
    Gom truy vấn toàn bộ ứng viên bằng user_id__in để tránh N+1.

    Returns: list [(other_user_id, similarity, other_vector), ...] giảm dần theo similarity.
    """
    if not my_vector:
        return []

    song_ids = list(my_vector.keys())

    other_user_ids = set(
        Like.objects.filter(song_id__in=song_ids)
        .exclude(user_id=user_id)
        .values_list('user_id', flat=True)[:SIMILAR_USER_CANDIDATE_LIMIT]
    ) | set(
        Rating.objects.filter(song_id__in=song_ids)
        .exclude(user_id=user_id)
        .values_list('user_id', flat=True)[:SIMILAR_USER_CANDIDATE_LIMIT]
    ) | set(
        ListenHistory.objects.filter(song_id__in=song_ids)
        .exclude(user_id=user_id)
        .values_list('user_id', flat=True)[:SIMILAR_USER_CANDIDATE_LIMIT]
    )

    candidate_ids = list(other_user_ids)[:SIMILAR_USER_CANDIDATE_LIMIT]
    if not candidate_ids:
        return []

    vectors = {uid: {} for uid in candidate_ids}
    for uid, song_id in Like.objects.filter(user_id__in=candidate_ids).values_list('user_id', 'song_id'):
        vec = vectors.get(uid)
        if vec is not None:
            vec[song_id] = vec.get(song_id, 0) + LIKE_WEIGHT

    for uid, song_id, score in Rating.objects.filter(user_id__in=candidate_ids).values_list('user_id', 'song_id', 'score'):
        vec = vectors.get(uid)
        if vec is not None:
            vec[song_id] = vec.get(song_id, 0) + score

    listen_rows = (
        ListenHistory.objects.filter(user_id__in=candidate_ids)
        .values('user_id', 'song_id')
        .annotate(cnt=Count('id'))
    )
    for row in listen_rows:
        vec = vectors.get(row['user_id'])
        if vec is not None:
            capped = min(row['cnt'], LISTEN_CAP)
            vec[row['song_id']] = vec.get(row['song_id'], 0) + capped * LISTEN_WEIGHT

    similarities = []
    for other_id in candidate_ids:
        other_vector = vectors[other_id]
        sim = _cosine_similarity(my_vector, other_vector)
        if sim > 0:
            similarities.append((other_id, sim, other_vector))

    similarities.sort(key=lambda x: x[1], reverse=True)
    return similarities[:SIMILAR_USER_TOP_K]


def _collaborative_scores(user_id, my_vector: dict, exclude_ids: set) -> dict:
    """Chấm điểm bài hát dựa trên việc những user có gu giống mình đã thích gì."""
    similar_users = _find_similar_users(user_id, my_vector)
    scores = {}
    for other_id, sim, other_vector in similar_users:
        for song_id, weight in other_vector.items():
            if song_id in exclude_ids:
                continue
            scores[song_id] = scores.get(song_id, 0) + sim * weight
    return scores


# Lý do gợi ý (hiển thị cho user, kiểu "Vì bạn thích...")

def _reco_reason(song, taste: dict, content_score: float, collab_score: float) -> str:
    if collab_score and collab_score >= content_score:
        return 'Người nghe có gu giống bạn cũng thích bài này'
    genre_map = taste.get('genre', {})
    artist_map = taste.get('artist', {})
    if song.genre_id and (genre_map.get(song.genre_id) or genre_map.get(str(song.genre_id))):
        return f'Vì bạn hay nghe thể loại {song.genre.name}'
    if artist_map.get(song.artist_id) or artist_map.get(str(song.artist_id)):
        return f'Vì bạn hay nghe nghệ sĩ {song.artist.get_display_name()}'
    return 'Đang thịnh hành trên PlayMood'


def _build_taste_cache_payload(taste: dict) -> dict:
    return {
        'genre': {str(k): float(v) for k, v in taste.get('genre', {}).items()},
        'artist': {str(k): float(v) for k, v in taste.get('artist', {}).items()},
    }


# Public API

def _rank_hybrid_candidates(
    user_id,
    my_vector: dict,
    taste: dict,
    candidate_qs,
    collab_exclude_ids: set,
    page: int,
    page_size: int,
    personal_scores: dict | None = None,
) -> tuple[list, dict, dict, dict]:
    """Chấm điểm Hybrid (Content + Collaborative/Personal + Popularity) trên candidate_qs."""
    content_raw = _content_scores(taste, candidate_qs)
    collab_raw = _collaborative_scores(user_id, my_vector, collab_exclude_ids)
    content = _normalize(content_raw)
    norm_collab = _normalize(collab_raw)

    if personal_scores:
        norm_personal = _normalize(personal_scores)
        if norm_collab and norm_personal:
            collab_signal = {
                sid: 0.5 * norm_collab.get(sid, 0.0) + 0.5 * norm_personal.get(sid, 0.0)
                for sid in set(norm_collab) | set(norm_personal)
            }
        else:
            collab_signal = norm_collab or norm_personal
    else:
        collab_signal = norm_collab

    top_pop_rows = list(
        candidate_qs.order_by('-is_trending', '-play_count')
        .values_list('id', 'artist_id', 'play_count')[:POPULARITY_CANDIDATE_LIMIT]
    )
    artist_by_song = {sid: aid for sid, aid, _ in top_pop_rows}
    play_counts = {sid: pc for sid, _aid, pc in top_pop_rows}
    max_play = max(play_counts.values(), default=0)

    extra_ids = (set(content) | set(collab_signal)) - set(play_counts)
    if extra_ids:
        for sid, aid, pc in candidate_qs.filter(id__in=extra_ids).values_list('id', 'artist_id', 'play_count'):
            play_counts[sid] = pc
            artist_by_song[sid] = aid
            if pc > max_play:
                max_play = pc

    # Đảm bảo tín hiệu collab/personal không lọt bài ngoài candidate_qs (bài đã ẩn, nghệ sĩ bị block, rating thấp)
    collab_signal = {sid: val for sid, val in collab_signal.items() if sid in play_counts}

    popularity = (
        {sid: pc / max_play for sid, pc in play_counts.items()}
        if max_play > 0
        else {}
    )

    all_ids = set(content) | set(collab_signal) | set(popularity)
    hybrid = {
        song_id: (
            ALPHA_CONTENT * content.get(song_id, 0)
            + BETA_COLLAB * collab_signal.get(song_id, 0)
            + GAMMA_POPULARITY * popularity.get(song_id, 0)
        )
        for song_id in all_ids
    }
    ranked_ids = sorted(hybrid, key=lambda k: hybrid[k], reverse=True)

    # Nếu hybrid chưa đủ dữ liệu và vẫn còn bài chưa nằm trong top_pop_rows, lấp đầy bằng trending
    if len(ranked_ids) < page * page_size and len(top_pop_rows) >= POPULARITY_CANDIDATE_LIMIT:
        fallback_rows = list(
            candidate_qs.exclude(id__in=ranked_ids)
            .order_by('-is_trending', '-play_count')
            .values_list('id', 'artist_id')[: page_size * 2]
        )
        for sid, aid in fallback_rows:
            ranked_ids.append(sid)
            artist_by_song[sid] = aid

    return ranked_ids, artist_by_song, content_raw, collab_raw


def _get_relisten_recommendations(
    user,
    my_vector: dict,
    liked_ids: set,
    dismissed_ids: set,
    blocked_artist_ids: set,
    viewer_ratings_map: dict,
    taste: dict,
    page: int,
    page_size: int,
) -> dict:
    """
    Fallback cá nhân hóa khi user đã nghe hết bài mới:
    gợi ý lại các bài phù hợp nhất theo gu (vẫn loại bài đã dismiss, nghệ sĩ bị block và ưu tiên né bài đánh giá <= 2 sao).
    """
    relisten_qs = (
        Song.objects.filter(status=Song.STATUS_PUBLISHED)
        .exclude(id__in=dismissed_ids)
        .exclude(artist_id__in=blocked_artist_ids)
    )
    low_rated_ids = {sid for sid, score in viewer_ratings_map.items() if score <= 2}
    if low_rated_ids:
        without_low_rated = relisten_qs.exclude(id__in=low_rated_ids)
        if without_low_rated.exists():
            relisten_qs = without_low_rated

    personal_scores = {
        sid: float(weight)
        for sid, weight in my_vector.items()
        if sid not in dismissed_ids and sid not in low_rated_ids
    }
    ranked_ids, _artist_by_song, content_raw, collab_raw = _rank_hybrid_candidates(
        user_id=user.id,
        my_vector=my_vector,
        taste=taste,
        candidate_qs=relisten_qs,
        collab_exclude_ids=dismissed_ids,
        page=page,
        page_size=page_size,
        personal_scores=personal_scores,
    )
    total = len(ranked_ids)
    start = (page - 1) * page_size
    page_ids = ranked_ids[start:start + page_size]

    songs_by_id = {
        s.id: s
        for s in relisten_qs.filter(id__in=page_ids).select_related('artist', 'artist__artist_profile', 'genre')
    }
    items = _serialize_reco_page(
        [(songs_by_id[i], content_raw.get(i, 0), collab_raw.get(i, 0)) for i in page_ids if i in songs_by_id],
        taste,
        user,
        liked_ids=liked_ids,
        ratings_map=viewer_ratings_map,
    )
    return {
        'items': items,
        'pagination': {'page': page, 'page_size': page_size, 'total': total},
        'source': 'relisten_hybrid',
    }


def get_recommendations_for_user(user, page: int = 1, page_size: int = 20) -> dict:
    """
    Gợi ý bài hát hybrid cho 1 user đã đăng nhập.
    - Ưu tiên 1: Đọc cache đã pre-compute từ VM2 (Recommender qua Redis), lọc UUID hợp lệ.
    - Ưu tiên 2: Đọc cache fallback Hybrid nội bộ (5 phút) nếu có.
    - Ưu tiên 3: Tính Hybrid / Trending nội bộ (đã gom N+1) và cache lại 5 phút.
    - Ưu tiên 4: Nếu đã nghe hết mọi bài mới, gợi ý lại bài cũ phù hợp nhất theo gu (trừ bài đã dismiss/block).
    """
    user_id = user.id
    my_vector, exclude_ids, viewer_ratings_map, liked_ids, dismissed_ids = _get_user_behavior_bundle(user_id)
    blocked_artist_ids = _get_blocked_user_ids(user_id)

    base_qs = (
        Song.objects.filter(status=Song.STATUS_PUBLISHED)
        .exclude(id__in=exclude_ids)
        .exclude(artist_id__in=blocked_artist_ids)
    )
    exclude_ids_str = {str(eid) for eid in exclude_ids}
    blocked_artist_str = {str(aid) for aid in blocked_artist_ids}

    # 1. Kiểm tra cache từ VM2 (Recommender) qua Redis
    cached_song_ids = get_cached_recommendations(user_id)
    if cached_song_ids:
        valid_ids = []
        seen_ids = set()
        for raw_sid in cached_song_ids:
            norm_sid = _parse_valid_uuid_str(raw_sid)
            if not norm_sid or norm_sid in exclude_ids_str or norm_sid in seen_ids:
                continue
            seen_ids.add(norm_sid)
            valid_ids.append(norm_sid)

        if valid_ids:
            total = len(valid_ids)
            start = (page - 1) * page_size
            page_ids = valid_ids[start:start + page_size]

            # Dùng base_qs để đảm bảo loại bỏ bài bị ẩn và nghệ sĩ bị chặn 2 chiều
            songs_map = {
                str(s.id): s
                for s in base_qs.filter(id__in=page_ids).select_related('artist', 'artist__artist_profile', 'genre')
            }

            items = _serialize_reco_page(
                [(songs_map[str(i)], 1, 1) for i in page_ids if str(i) in songs_map],
                {'genre': {}, 'artist': {}},
                user,
                liked_ids=set(),
                ratings_map=viewer_ratings_map,
            )

            # Chỉ trả về khi có ít nhất 1 bài hát hợp lệ trên trang này
            if items:
                return {
                    'items': items,
                    'pagination': {'page': page, 'page_size': page_size, 'total': total},
                    'source': 'recsys_service',
                }

    # 2. Nếu không có cache (hoặc cache không có UUID hợp lệ), kiểm tra cold-start hoặc fallback cache
    if not my_vector:
        # Cold-start: chưa có dữ liệu hành vi -> trending
        start = (page - 1) * page_size
        trending_qs = base_qs.select_related('artist', 'artist__artist_profile', 'genre').order_by('-is_trending', '-play_count')
        total = trending_qs.count()
        page_songs = list(trending_qs[start:start + page_size])
        items = _serialize_reco_page(
            [(s, 0, 0) for s in page_songs],
            {'genre': {}, 'artist': {}},
            user,
            liked_ids=set(),
            ratings_map=viewer_ratings_map,
        )
        return {
            'items': items,
            'pagination': {'page': page, 'page_size': page_size, 'total': total},
            'source': 'trending',
        }

    fallback_cache_key = f'recsys:hybrid_fallback:{user_id}'
    cached_fallback = None
    try:
        cached_fallback = cache.get(fallback_cache_key)
    except Exception as exc:
        logger.warning('Lỗi đọc cache fallback Hybrid cho user %s: %s', user_id, exc)

    if isinstance(cached_fallback, dict) and isinstance(cached_fallback.get('ranked'), list):
        filtered_entries = [
            entry for entry in cached_fallback['ranked']
            if entry[0] not in exclude_ids_str and entry[1] not in blocked_artist_str
        ]
        if filtered_entries:
            total = len(filtered_entries)
            start = (page - 1) * page_size
            page_entries = filtered_entries[start:start + page_size]
            page_ids = [entry[0] for entry in page_entries]
            songs_by_id = {
                str(s.id): s
                for s in base_qs.filter(id__in=page_ids).select_related('artist', 'artist__artist_profile', 'genre')
            }
            cached_taste = cached_fallback.get('taste') or {'genre': {}, 'artist': {}}
            items = _serialize_reco_page(
                [(songs_by_id[sid], c_score, col_score) for sid, _aid, c_score, col_score in page_entries if sid in songs_by_id],
                cached_taste,
                user,
                liked_ids=set(),
                ratings_map=viewer_ratings_map,
            )
            if items:
                return {
                    'items': items,
                    'pagination': {'page': page, 'page_size': page_size, 'total': total},
                    'source': 'hybrid',
                }

    taste = _taste_profile(my_vector)

    ranked_ids, artist_by_song, content_raw, collab_raw = _rank_hybrid_candidates(
        user_id=user_id,
        my_vector=my_vector,
        taste=taste,
        candidate_qs=base_qs,
        collab_exclude_ids=exclude_ids,
        page=page,
        page_size=page_size,
    )

    total = len(ranked_ids)
    if total == 0 and not base_qs.exists():
        return _get_relisten_recommendations(
            user=user,
            my_vector=my_vector,
            liked_ids=liked_ids,
            dismissed_ids=dismissed_ids,
            blocked_artist_ids=blocked_artist_ids,
            viewer_ratings_map=viewer_ratings_map,
            taste=taste,
            page=page,
            page_size=page_size,
        )

    start = (page - 1) * page_size
    page_ids = ranked_ids[start:start + page_size]

    songs_by_id = {
        s.id: s
        for s in base_qs.filter(id__in=page_ids).select_related('artist', 'artist__artist_profile', 'genre')
    }

    # Đảm bảo artist_id có đủ trước khi cache fallback Hybrid 5 phút
    for sid, song in songs_by_id.items():
        artist_by_song.setdefault(sid, song.artist_id)

    try:
        cache_entries = [
            (
                str(sid),
                str(artist_by_song.get(sid, '')),
                float(content_raw.get(sid, 0)),
                float(collab_raw.get(sid, 0)),
            )
            for sid in ranked_ids[:200]
        ]
        cache.set(
            fallback_cache_key,
            {'ranked': cache_entries, 'taste': _build_taste_cache_payload(taste)},
            timeout=HYBRID_FALLBACK_CACHE_TTL,
        )
    except Exception as exc:
        logger.warning('Lỗi ghi cache fallback Hybrid cho user %s: %s', user_id, exc)

    items = _serialize_reco_page(
        [(songs_by_id[i], content_raw.get(i, 0), collab_raw.get(i, 0)) for i in page_ids if i in songs_by_id],
        taste,
        user,
        liked_ids=set(),
        ratings_map=viewer_ratings_map,
    )

    return {
        'items': items,
        'pagination': {'page': page, 'page_size': page_size, 'total': total},
        'source': 'hybrid',
    }


def get_similar_songs(song_id, viewer=None, limit: int = 10) -> list:
    """
    "Nghe tiếp bài tương tự" - content-based từ 1 bài hát cụ thể, không cần
    lịch sử của user. Không yêu cầu đăng nhập.

    Ưu tiên: cùng nghệ sĩ (2đ) > cùng thể loại (1đ) > được like bởi cùng
    nhóm user từng like bài gốc (item-based CF đơn giản, 0.5đ/lượt like chung).
    """
    try:
        anchor = Song.objects.select_related('artist', 'genre').get(
            id=song_id, status=Song.STATUS_PUBLISHED
        )
    except Song.DoesNotExist:
        raise SongNotFound()

    scores = {}

    same_artist_ids = Song.objects.filter(
        artist_id=anchor.artist_id, status=Song.STATUS_PUBLISHED
    ).exclude(id=anchor.id).values_list('id', flat=True)
    for song_id_ in same_artist_ids:
        scores[song_id_] = scores.get(song_id_, 0) + 2.0

    if anchor.genre_id:
        same_genre_ids = Song.objects.filter(
            genre_id=anchor.genre_id, status=Song.STATUS_PUBLISHED
        ).exclude(id=anchor.id).values_list('id', flat=True)
        for song_id_ in same_genre_ids:
            scores[song_id_] = scores.get(song_id_, 0) + 1.0

    co_liking_user_ids = Like.objects.filter(song_id=anchor.id).values_list(
        'user_id', flat=True
    )[:200]
    co_liked = (
        Like.objects.filter(user_id__in=co_liking_user_ids)
        .exclude(song_id=anchor.id)
        .values('song_id')
        .annotate(cnt=Count('id'))
    )
    for row in co_liked:
        scores[row['song_id']] = scores.get(row['song_id'], 0) + row['cnt'] * 0.5

    ranked_ids = sorted(scores, key=lambda k: scores[k], reverse=True)[:limit]

    songs_by_id = {
        s.id: s
        for s in Song.objects.filter(id__in=ranked_ids, status=Song.STATUS_PUBLISHED)
        .select_related('artist', 'genre')
    }
    return [
        songs_by_id[i].to_dict(viewer=viewer, include_stats=False)
        for i in ranked_ids
        if i in songs_by_id
    ]


def _serialize_reco_page(
    ordered_songs_with_scores: list,
    taste: dict,
    viewer,
    liked_ids: set | None = None,
    ratings_map: dict | None = None,
) -> list:
    """Serialize danh sách bài hát gợi ý theo lô, tránh N+1 từ Song.to_dict(include_viewer_state=True)."""
    if not ordered_songs_with_scores:
        return []

    is_auth = bool(viewer and getattr(viewer, 'id', None) and viewer.is_authenticated)
    song_ids = [s.id for s, _c, _col in ordered_songs_with_scores]

    if is_auth:
        if liked_ids is None:
            liked_ids = set(
                Like.objects.filter(user_id=viewer.id, song_id__in=song_ids).values_list('song_id', flat=True)
            )
        if ratings_map is None:
            ratings_map = dict(
                Rating.objects.filter(user_id=viewer.id, song_id__in=song_ids).values_list('song_id', 'score')
            )
    else:
        liked_ids = set()
        ratings_map = {}

    items = []
    for song, content_score, collab_score in ordered_songs_with_scores:
        data = song.to_dict(viewer=viewer, include_stats=False, include_viewer_state=False)
        if is_auth:
            data['is_liked'] = song.id in liked_ids
            data['my_rating'] = ratings_map.get(song.id)
        data['recommendation_reason'] = _reco_reason(song, taste, content_score, collab_score)
        items.append(data)
    return items


def _to_reco_item(song, taste: dict, content_score: float, collab_score: float, viewer) -> dict:
    data = song.to_dict(viewer=viewer, include_stats=False, include_viewer_state=True)
    data['recommendation_reason'] = _reco_reason(song, taste, content_score, collab_score)
    return data


def get_recommended_artists(user, limit: int = 10) -> list:
    """
    Gợi ý nghệ sĩ dựa trên gu nghe của user.

    Thuật toán:
        1. Lấy danh sách artist_id mà user đã tương tác (Like / Rate / Listen),
           cho điểm theo mức độ tương tác (như LIKE_WEIGHT, LISTEN_WEIGHT).
        2. Loại bỏ các nghệ sĩ mà user đã bị block.
        3. Fallback nếu chưa có dữ liệu: nghệ sĩ có tổng play_count cao nhất.
    """
    user_id = user.id

    blocked_artist_ids = _get_blocked_user_ids(user_id)

    # Tính điểm cho từng artist dựa trên tương tác
    artist_scores: dict = {}

    # Lượt Like
    liked_artist_ids = (
        Like.objects.filter(user_id=user_id)
        .values_list('song__artist_id', flat=True)
    )
    for aid in liked_artist_ids:
        if aid:
            artist_scores[aid] = artist_scores.get(aid, 0) + LIKE_WEIGHT

    # Lịch sử nghe
    listened_artist_ids = (
        ListenHistory.objects.filter(user_id=user_id)
        .values_list('song__artist_id', flat=True)
    )
    for aid in listened_artist_ids:
        if aid:
            artist_scores[aid] = artist_scores.get(aid, 0) + LISTEN_WEIGHT

    # Lọc bỏ blocked và chỉ giữ artist (role='artist')
    candidate_ids = [
        aid for aid in artist_scores
        if aid and aid not in blocked_artist_ids
    ]

    if candidate_ids:
        ranked_ids = sorted(candidate_ids, key=lambda k: artist_scores[k], reverse=True)[:limit]
        artists = {
            u.id: u
            for u in User.objects.filter(id__in=ranked_ids, role=User.ROLE_ARTIST)
        }
        result = [artists[i].to_dict() for i in ranked_ids if i in artists]
    else:
        # Cold-start: top artist theo tổng play_count
        top_qs = (
            Song.objects.filter(status=Song.STATUS_PUBLISHED)
            .exclude(artist_id__in=blocked_artist_ids)
            .values('artist_id')
            .annotate(total_plays=Sum('play_count'))
            .order_by('-total_plays')[:limit]
        )
        artist_ids = [row['artist_id'] for row in top_qs]
        artists = {
            u.id: u
            for u in User.objects.filter(id__in=artist_ids, role=User.ROLE_ARTIST)
        }
        result = [artists[i].to_dict() for i in artist_ids if i in artists]

    return result


def get_recommended_playlists(user, limit: int = 10) -> list:
    """
    Gợi ý playlist công khai phù hợp với gu nghe của user.

    Thuật toán:
        1. Lấy set genre_id mà user hay nghe nhất từ taste profile.
        2. Ưu tiên playlist có nhiều bài hát thuộc các genre đó.
        3. Fallback nếu chưa có dữ liệu / chưa đủ: playlist mới nhất hoặc được like nhiều.
    """
    user_id = user.id
    my_vector = _get_interaction_vector(user_id)

    blocked_user_ids = _get_blocked_user_ids(user_id)

    # related_name trên PlaylistSong.playlist FK là 'playlist_songs'
    base_qs = (
        Playlist.objects.filter(is_public=True)
        .exclude(owner_id__in=blocked_user_ids)
        .select_related('owner')
    )

    playlists = []

    if my_vector:
        taste = _taste_profile(my_vector)
        top_genre_ids = sorted(
            taste['genre'], key=lambda g: taste['genre'][g], reverse=True
        )[:5]

        if top_genre_ids:
            # Ưu tiên playlist có nhiều bài hát thuộc genre yêu thích
            # Sử dụng đúng related_name: playlist_songs
            scored = (
                base_qs
                .filter(playlist_songs__song__genre_id__in=top_genre_ids)
                .annotate(match_count=Count('playlist_songs', distinct=True))
                .order_by('-match_count', '-created_at')
                .distinct()
            )
            playlists = list(scored[:limit])

    # Lấp đầy bằng playlist mới nhất nếu chưa đủ
    if len(playlists) < limit:
        seen_ids = [p.id for p in playlists]
        extras = list(
            base_qs
            .exclude(id__in=seen_ids)
            .order_by('-created_at')[:limit - len(playlists)]
        )
        playlists += extras

    viewer = user if getattr(user, 'is_authenticated', False) else None
    return [p.to_dict(viewer=viewer) for p in playlists]


# Mood-based Recommendation

from social.models import Mood, MoodType  # noqa: E402

# Mapping từ keyword trong tên cảm xúc → keyword tên genre (tiếng Việt + EN)
# Thuật toán sẽ dùng CONTAINS để match, không phân biệt hoa/thường
MOOD_GENRE_MAP: dict[str, list[str]] = {
    'vui':        ['pop', 'dance', 'kpop', 'edm'],
    'hạnh phúc':  ['pop', 'dance', 'kpop'],
    'phấn khích': ['edm', 'dance', 'hip hop', 'hip-hop', 'pop'],
    'buồn':       ['ballad', 'acoustic', 'indie', 'slow'],
    'cô đơn':     ['ballad', 'acoustic', 'indie'],
    'nhớ nhà':    ['ballad', 'acoustic', 'indie'],
    'thư giãn':   ['lofi', 'chill', 'jazz', 'acoustic', 'classical'],
    'bình yên':   ['lofi', 'chill', 'acoustic', 'classical'],
    'học':        ['lofi', 'chill', 'classical', 'instrumental'],
    'làm việc':   ['lofi', 'chill', 'edm'],
    'năng lượng': ['rock', 'edm', 'hip hop', 'hip-hop', 'pop'],
    'tập luyện':  ['edm', 'hip hop', 'rock'],
    'lãng mạn':   ['ballad', 'r&b', 'acoustic'],
    'yêu':        ['ballad', 'r&b', 'pop'],
    'tức':        ['rock', 'metal', 'hip hop', 'hip-hop'],
    'lo lắng':    ['chill', 'lofi', 'acoustic'],
    'căng thẳng': ['chill', 'lofi', 'classical'],
    'hoài niệm':  ['ballad', 'acoustic', 'indie', 'oldies'],
    'tự tin':     ['hip hop', 'hip-hop', 'pop', 'r&b'],
    'buồn ngủ':   ['lofi', 'chill', 'classical', 'acoustic'],
}

# Trọng số kết hợp 2 tín hiệu mood
MOOD_ALPHA_GENRE = 0.55      # genre mapping (rule-based)
MOOD_BETA_CO_MOOD = 0.45     # co-mood collaborative


def _match_genre_ids_for_mood(mood_name: str) -> list:
    """
    Từ tên cảm xúc (vd: 'Vui Vẻ'), tra MOOD_GENRE_MAP bằng substring matching
    để tìm tập genre_id phù hợp trong DB.
    """
    mood_name_lower = mood_name.lower()
    matched_keywords: set[str] = set()

    for keyword, genre_keywords in MOOD_GENRE_MAP.items():
        if keyword in mood_name_lower:
            matched_keywords.update(genre_keywords)

    if not matched_keywords:
        return []

    # Build OR query: genre.name ICONTAINS bất kỳ keyword nào
    from django.db.models import Q
    q = Q()
    for kw in matched_keywords:
        q |= Q(name__icontains=kw)

    return list(Genre.objects.filter(q).values_list('id', flat=True))


def _co_mood_listen_scores(mood_type_id, exclude_ids: set, limit_users: int = 100) -> dict:
    """
    Collaborative filtering theo tâm trạng:
    Tìm các user hiện đang (hoặc gần đây nhất) có cùng mood_type_id,
    lấy lịch sử nghe của họ → score bài theo số lượt nghe chung.
    """
    # Lấy user_id của những người có cùng mood_type (kể cả đã hết hạn —
    # dùng mood gần nhất để tăng coverage)
    co_mood_user_ids = list(
        Mood.objects.filter(mood_type_id=mood_type_id)
        .values_list('user_id', flat=True)
        .distinct()[:limit_users]
    )
    if not co_mood_user_ids:
        return {}

    listen_counts = (
        ListenHistory.objects.filter(user_id__in=co_mood_user_ids)
        .exclude(song_id__in=exclude_ids)
        .values('song_id')
        .annotate(cnt=Count('id'))
    )
    return {row['song_id']: row['cnt'] for row in listen_counts}


def get_songs_for_mood(mood_type_id, user=None, page: int = 1, limit: int = 20) -> dict:
    """
    Gợi ý bài hát phù hợp với 1 loại cảm xúc cụ thể.

    Thuật toán Hybrid (không cần migration):
        1. Genre Mapping  (55%): mood name → keyword → genre_ids → score theo genre match
        2. Co-Mood CF     (45%): user khác có cùng MoodType → lịch sử nghe của họ
        Fallback: nếu không đủ data → trending

    Args:
        mood_type_id: UUID của MoodType
        user:         User đang request (dùng để loại bài đã nghe)
        page:         Trang hiện tại (1-indexed)
        limit:        số bài trả về mỗi trang

    Returns:
        dict {items, total, mood_name, source}
    """
    try:
        mood_type = MoodType.objects.get(id=mood_type_id, is_active=True)
    except MoodType.DoesNotExist:
        return {'items': [], 'total': 0, 'mood_name': '', 'source': 'not_found'}

    viewer = user if getattr(user, 'is_authenticated', False) else None
    user_id = viewer.id if viewer else None

    # Bài hát cần loại trừ (đã nghe / đã like / đã dismiss)
    exclude_ids: set = set()
    if user_id:
        exclude_ids = _excluded_song_ids(user_id)

    blocked_artist_ids: set = _get_blocked_user_ids(user_id) if user_id else set()

    base_qs = (
        Song.objects.filter(status=Song.STATUS_PUBLISHED)
        .exclude(id__in=exclude_ids)
        .exclude(artist_id__in=blocked_artist_ids)
        .select_related('artist', 'genre')
    )

    # Tín hiệu 1: Genre Mapping
    genre_ids = _match_genre_ids_for_mood(mood_type.name)
    genre_raw: dict = {}
    if genre_ids:
        for sid, play_count in base_qs.filter(genre_id__in=genre_ids).values_list('id', 'play_count'):
            # Bonus thêm cho bài thịnh hành trong genre đó
            genre_raw[sid] = 1.0 + (play_count / max(play_count, 1)) * 0.2

    # Tín hiệu 2: Co-Mood Collaborative Filtering
    co_mood_raw = _co_mood_listen_scores(mood_type_id, exclude_ids)

    genre_norm = _normalize(genre_raw)
    co_mood_norm = _normalize(co_mood_raw)

    all_ids = set(genre_norm) | set(co_mood_norm)

    start = (page - 1) * limit
    end = start + limit

    if not all_ids:
        # Cold-start hoàn toàn: dùng trending
        trending = list(
            base_qs.order_by('-is_trending', '-play_count')[start:end]
        )
        return {
            'items': [s.to_dict(viewer=viewer, include_stats=False) for s in trending],
            'total': len(trending), # This isn't true total but helps frontend know if it's empty
            'mood_name': mood_type.name,
            'source': 'trending',
        }

    hybrid: dict = {
        sid: (
            MOOD_ALPHA_GENRE * genre_norm.get(sid, 0)
            + MOOD_BETA_CO_MOOD * co_mood_norm.get(sid, 0)
        )
        for sid in all_ids
    }
    # Sort all items
    all_ranked_ids = sorted(hybrid, key=lambda k: hybrid[k], reverse=True)
    
    # Get current page
    ranked_ids = all_ranked_ids[start:end]

    # Lấp đầy nếu chưa đủ limit
    if len(ranked_ids) < limit:
        # Nếu đã hết hybrid items, tính toán xem cần bỏ qua bao nhiêu fallback items
        fallback_offset = max(0, start - len(all_ranked_ids))
        fallback_limit = limit - len(ranked_ids)
        
        fallback = list(
            base_qs.exclude(id__in=all_ranked_ids)
            .order_by('-is_trending', '-play_count')
            .values_list('id', flat=True)[fallback_offset : fallback_offset + fallback_limit]
        )
        ranked_ids += fallback

    songs_by_id = {
        s.id: s
        for s in Song.objects.filter(id__in=ranked_ids).select_related('artist', 'genre')
    }
    items = [
        songs_by_id[i].to_dict(viewer=viewer, include_stats=False)
        for i in ranked_ids
        if i in songs_by_id
    ]

    source = 'hybrid' if (genre_raw or co_mood_raw) else 'trending'
    return {
        'items': items,
        'total': len(items),
        'mood_name': mood_type.name,
        'mood_emoji': mood_type.emoji,
        'source': source,
    }


def get_playlists_for_mood(mood_type_id, user=None, page: int = 1, limit: int = 10) -> dict:
    """
    Gợi ý playlist phù hợp với tâm trạng.

    Thuật toán:
        1. Lấy genre_ids của mood → playlist có nhiều bài genre đó
        2. User khác cùng mood → playlist họ thêm vào (nếu có)
        3. Fallback: playlist mới nhất công khai
    """
    try:
        mood_type = MoodType.objects.get(id=mood_type_id, is_active=True)
    except MoodType.DoesNotExist:
        return {'items': [], 'total': 0, 'mood_name': '', 'source': 'not_found'}

    viewer = user if getattr(user, 'is_authenticated', False) else None
    user_id = viewer.id if viewer else None

    blocked_user_ids: set = _get_blocked_user_ids(user_id) if user_id else set()

    base_qs = (
        Playlist.objects.filter(is_public=True)
        .exclude(owner_id__in=blocked_user_ids)
        .select_related('owner')
    )

    playlists = []

    start = (page - 1) * limit
    end = start + limit

    # Tín hiệu 1: Genre match
    genre_ids = _match_genre_ids_for_mood(mood_type.name)
    
    # We query all matched playlists
    all_matched = []
    if genre_ids:
        from django.db.models import Count as _Count
        all_matched = list(
            base_qs
            .filter(playlist_songs__song__genre_id__in=genre_ids)
            .annotate(match_count=_Count('playlist_songs', distinct=True))
            .order_by('-match_count', '-created_at')
            .distinct()
        )
        
    playlists = all_matched[start:end]

    # Lấp đầy bằng playlist mới nhất nếu chưa đủ
    if len(playlists) < limit:
        # Calculate offsets for fallback
        fallback_offset = max(0, start - len(all_matched))
        fallback_limit = limit - len(playlists)
        
        seen_ids = [p.id for p in all_matched] # Exclude all matched, not just current page
        extras = list(
            base_qs.exclude(id__in=seen_ids)
            .order_by('-created_at')[fallback_offset : fallback_offset + fallback_limit]
        )
        playlists += extras

    items = [p.to_dict(viewer=viewer) for p in playlists]
    return {
        'items': items,
        'total': len(items), # Simplified total
        'mood_name': mood_type.name,
        'mood_emoji': mood_type.emoji,
        'source': 'genre_match' if genre_ids else 'latest',
    }
