# recommendations/tests.py - Unit tests cho độ tương đồng Cosine, selectors và service dismiss gợi ý
"""
recommendations/tests.py
=========================
Unit tests cho app recommendations.

Chạy tests:
    python manage.py test recommendations --verbosity=2
"""

from unittest.mock import patch, MagicMock
from django.test import Client, TestCase, override_settings

from accounts.models import User
from music.models import Genre, Song, Like, Rating
from recommendations.selectors import (
    get_recommendations_for_user,
    get_similar_songs,
    _cosine_similarity,
)
from recommendations.services import dismiss_recommendation
from music.exceptions import SongNotFound


def make_user(username, role='user'):
    return User.objects.create_user(
        username=username, email=f'{username}@test.com', password='Test1234', role=role
    )


def make_song(title, artist, genre=None, play_count=0):
    return Song.objects.create(
        title=title,
        artist=artist,
        genre=genre,
        audio_file='audio/fake.mp3',
        status=Song.STATUS_PUBLISHED,
        play_count=play_count,
    )


class CosineSimilarityTests(TestCase):
    def test_identical_vectors_are_fully_similar(self):
        vec = {'a': 3, 'b': 2}
        self.assertAlmostEqual(_cosine_similarity(vec, vec), 1.0)

    def test_disjoint_vectors_have_zero_similarity(self):
        self.assertEqual(_cosine_similarity({'a': 1}, {'b': 1}), 0.0)

    def test_empty_vector_has_zero_similarity(self):
        self.assertEqual(_cosine_similarity({}, {'a': 1}), 0.0)


class RecommendationSelectorTests(TestCase):
    def setUp(self):
        self.artist1 = make_user('artist1', role='artist')
        self.artist2 = make_user('artist2', role='artist')
        self.viewer = make_user('viewer')
        self.twin = make_user('twin')  # user có gu giống viewer -> nguồn collaborative

        self.pop = Genre.objects.create(name='Pop')
        self.rock = Genre.objects.create(name='Rock')

        self.song_pop_1 = make_song('Pop 1', self.artist1, genre=self.pop)
        self.song_pop_2 = make_song('Pop 2', self.artist1, genre=self.pop)
        self.song_rock_1 = make_song('Rock 1', self.artist2, genre=self.rock)

    def test_cold_start_falls_back_to_trending(self):
        # viewer chưa Like/Rate/nghe bài nào -> phải trả về nguồn 'trending'
        result = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(result['source'], 'trending')

    def test_excludes_already_liked_songs(self):
        Like.objects.create(user=self.viewer, song=self.song_pop_1)
        # twin thích cả 2 bài pop -> tạo tín hiệu content + collaborative
        Like.objects.create(user=self.twin, song=self.song_pop_1)
        Like.objects.create(user=self.twin, song=self.song_pop_2)

        result = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        recommended_ids = {item['id'] for item in result['items']}
        self.assertNotIn(str(self.song_pop_1.id), recommended_ids)

    def test_content_based_prefers_same_genre(self):
        Like.objects.create(user=self.viewer, song=self.song_pop_1)
        Rating.objects.create(user=self.twin, song=self.song_pop_2, score=5)
        Like.objects.create(user=self.twin, song=self.song_pop_2)

        result = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        recommended_ids = [item['id'] for item in result['items']]
        # bài pop còn lại nên được gợi ý trước bài rock (không liên quan gu nghe)
        self.assertIn(str(self.song_pop_2.id), recommended_ids)


class SimilarSongsSelectorTests(TestCase):
    def setUp(self):
        self.artist = make_user('artist1', role='artist')
        self.genre = Genre.objects.create(name='Pop')
        self.anchor = make_song('Anchor', self.artist, genre=self.genre)
        self.same_artist_song = make_song('Same Artist', self.artist, genre=self.genre)

    def test_similar_songs_includes_same_artist(self):
        items = get_similar_songs(self.anchor.id, viewer=None, limit=5)
        ids = [item['id'] for item in items]
        self.assertIn(str(self.same_artist_song.id), ids)

    def test_raises_when_song_not_found(self):
        with self.assertRaises(SongNotFound):
            get_similar_songs('00000000-0000-0000-0000-000000000000', viewer=None, limit=5)


class DismissRecommendationServiceTests(TestCase):
    def setUp(self):
        self.user = make_user('viewer')
        self.artist = make_user('artist1', role='artist')
        self.song = make_song('Song', self.artist)

    def test_dismiss_then_undo(self):
        dismissed = dismiss_recommendation(self.user, self.song.id)
        self.assertTrue(dismissed)

        undone = dismiss_recommendation(self.user, self.song.id)
        self.assertFalse(undone)


class ReliabilitySettingsAndHealthTests(TestCase):
    @override_settings(REDIS_URL='redis://127.0.0.1:6379/0')
    @patch('redis.from_url')
    def test_recsys_redis_client_sets_half_second_timeouts(self, mock_from_url):
        import music_platform.recsys_cache_sync as rcs
        rcs._redis_client = None
        rcs._redis_url_cached = None

        mock_client = MagicMock()
        mock_client.get.side_effect = TimeoutError('Redis timeout')
        mock_from_url.return_value = mock_client

        result = rcs.get_cached_recommendations('user-1')
        self.assertIsNone(result)
        mock_from_url.assert_called_once_with(
            'redis://127.0.0.1:6379/0',
            decode_responses=True,
            socket_timeout=0.5,
            socket_connect_timeout=0.5,
        )

    @patch('music_platform.health_checks.cache.set', side_effect=ConnectionError('Redis down'))
    def test_readiness_returns_200_degraded_when_redis_fails(self, _mock_cache_set):
        res = Client().get('/health/?type=readiness')
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body['status'], 'degraded')
        self.assertEqual(body['checks']['database'], 'ok')
        self.assertEqual(body['checks']['cache'], 'degraded')

    @patch('music_platform.health_checks.connection.ensure_connection', side_effect=RuntimeError('DB down'))
    def test_readiness_returns_503_when_database_fails(self, _mock_db):
        res = Client().get('/health/?type=readiness')
        self.assertEqual(res.status_code, 503)
        body = res.json()
        self.assertEqual(body['status'], 'unhealthy')
        self.assertEqual(body['checks']['database'], 'error')

    def test_base_settings_postgres_pooling_and_redis_timeouts(self):
        import importlib
        import music_platform.settings.base as base_settings
        with patch('decouple.config') as mock_cfg:
            def fake_cfg(key, default=None, cast=None):
                values = {
                    'SECRET_KEY': 'k',
                    'DEBUG': False,
                    'ALLOWED_HOSTS': '*',
                    'CSRF_TRUSTED_ORIGINS': 'http://localhost',
                    'FRONTEND_URL': 'http://localhost',
                    'CORS_ALLOWED_ORIGINS': 'http://localhost',
                    'DB_NAME': 'playmood_db',
                    'DB_USER': 'playmood_user',
                    'DB_PASSWORD': '123',
                    'DB_HOST': '192.168.1.30',
                    'DB_PORT': '5432',
                    'REDIS_URL': 'redis://:123@192.168.1.30:6379/0',
                    'KAFKA_ENABLED': False,
                    'KAFKA_BOOTSTRAP_SERVERS': '192.168.1.40:9092',
                    'CLOUDINARY_PREFIX': 'playmood',
                    'SESSION_COOKIE_AGE': 86400,
                    'RESEND_API_KEY': 'dummy',
                    'DEFAULT_FROM_EMAIL': 'noreply@playmood.local',
                    'RATELIMIT_ENABLE': False,
                }
                val = values.get(key, default)
                if cast is not None and not isinstance(val, bool) and callable(cast):
                    return cast(val)
                return val

            mock_cfg.side_effect = fake_cfg
            reloaded = importlib.reload(base_settings)
            self.assertEqual(reloaded.DATABASES['default']['CONN_MAX_AGE'], 60)
            self.assertTrue(reloaded.DATABASES['default']['CONN_HEALTH_CHECKS'])
            self.assertEqual(
                reloaded.CACHES['default']['OPTIONS'],
                {'socket_timeout': 0.5, 'socket_connect_timeout': 0.5},
            )
        importlib.reload(base_settings)


class P2PerformanceAndSafetyTests(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.artist1 = make_user('p2_artist1', role='artist')
        self.artist2 = make_user('p2_artist2', role='artist')
        self.artist3 = make_user('p2_artist3', role='artist')
        self.viewer = make_user('p2_viewer')

        self.pop = Genre.objects.create(name='PopP2')
        self.song_pop_1 = make_song('Pop P2 1', self.artist1, genre=self.pop, play_count=50)
        self.song_pop_2 = make_song('Pop P2 2', self.artist2, genre=self.pop, play_count=20)
        self.song_pop_3 = make_song('Pop P2 3', self.artist3, genre=self.pop, play_count=10)

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def test_find_similar_users_avoids_n_plus_1_with_many_candidates(self):
        from recommendations.selectors import _find_similar_users, _get_interaction_vector
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        Like.objects.create(user=self.viewer, song=self.song_pop_1)
        for idx in range(30):
            cand = make_user(f'p2_cand_{idx}')
            Like.objects.create(user=cand, song=self.song_pop_1)
            Like.objects.create(user=cand, song=self.song_pop_2)

        my_vec = _get_interaction_vector(self.viewer.id)
        with CaptureQueriesContext(connection) as ctx:
            similar = _find_similar_users(self.viewer.id, my_vec)

        self.assertEqual(len(similar), 25)
        # 3 query tìm candidate + 3 query gom vector (không phụ thuộc 30 hay 600 user)
        self.assertLessEqual(len(ctx), 6)

    @patch('recommendations.selectors.get_cached_recommendations', return_value=None)
    def test_fallback_hybrid_bounds_queries_and_caches_for_5_minutes(self, _mock_redis_recs):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        Like.objects.create(user=self.viewer, song=self.song_pop_1)
        for idx in range(25):
            cand = make_user(f'p2_h_cand_{idx}')
            Like.objects.create(user=cand, song=self.song_pop_1)
            Rating.objects.create(user=cand, song=self.song_pop_2, score=5)

        with CaptureQueriesContext(connection) as ctx_miss:
            res1 = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res1['source'], 'hybrid')
        self.assertLess(len(ctx_miss), 16)

        with CaptureQueriesContext(connection) as ctx_hit:
            res2 = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res2['source'], 'hybrid')
        self.assertEqual([i['id'] for i in res1['items']], [i['id'] for i in res2['items']])
        # Khi đã cache fallback 5 phút: chỉ còn query kiểm tra behavior/blocklist + fetch trang hiện tại
        self.assertLessEqual(len(ctx_hit), 6)

    @patch('recommendations.selectors.get_cached_recommendations', return_value=None)
    def test_bidirectional_block_excludes_both_blocked_and_blocking_artists(self, _mock_redis_recs):
        from accounts.models import BlockList

        Like.objects.create(user=self.viewer, song=self.song_pop_1)
        # artist2 bị viewer block; artist3 block viewer
        BlockList.objects.create(blocker=self.viewer, blocked=self.artist2)
        BlockList.objects.create(blocker=self.artist3, blocked=self.viewer)

        res = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        returned_ids = {item['id'] for item in res['items']}
        self.assertNotIn(str(self.song_pop_2.id), returned_ids)
        self.assertNotIn(str(self.song_pop_3.id), returned_ids)

    def test_non_uuid_ids_from_recsys_cache_do_not_crash_with_500(self):
        with patch(
            'recommendations.selectors.get_cached_recommendations',
            return_value=['S0001', 'not-a-uuid', str(self.song_pop_2.id)],
        ):
            res_mixed = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res_mixed['source'], 'recsys_service')
        self.assertEqual([item['id'] for item in res_mixed['items']], [str(self.song_pop_2.id)])

        with patch(
            'recommendations.selectors.get_cached_recommendations',
            return_value=['S0001', 'S0002'],
        ):
            res_only_csv = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res_only_csv['source'], 'trending')
        self.assertGreaterEqual(len(res_only_csv['items']), 1)


class RelistenFallbackRecommendationTests(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.artist1 = make_user('rl_artist1', role='artist')
        self.artist2 = make_user('rl_artist2', role='artist')
        self.artist3 = make_user('rl_artist3', role='artist')
        self.viewer = make_user('rl_viewer')

        self.pop = Genre.objects.create(name='PopRelisten')
        self.rock = Genre.objects.create(name='RockRelisten')

        self.song_pop_fav = make_song('Pop Fav', self.artist1, genre=self.pop, play_count=30)
        self.song_pop_casual = make_song('Pop Casual', self.artist1, genre=self.pop, play_count=10)
        self.song_rock_low = make_song('Rock Low', self.artist2, genre=self.rock, play_count=50)
        self.song_blocked_artist = make_song('Blocked Artist Song', self.artist3, genre=self.pop, play_count=90)

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    @patch('recommendations.selectors.get_cached_recommendations', return_value=None)
    def test_relisten_recommends_personalized_songs_when_all_listened(self, _mock_redis_recs):
        from accounts.models import BlockList
        from music.models import ListenHistory

        # User đã tương tác với toàn bộ bài hát trong hệ thống
        ListenHistory.objects.create(user=self.viewer, song=self.song_pop_fav)
        Like.objects.create(user=self.viewer, song=self.song_pop_fav)
        Rating.objects.create(user=self.viewer, song=self.song_pop_fav, score=5)

        ListenHistory.objects.create(user=self.viewer, song=self.song_pop_casual)
        ListenHistory.objects.create(user=self.viewer, song=self.song_rock_low)
        Rating.objects.create(user=self.viewer, song=self.song_rock_low, score=1)
        ListenHistory.objects.create(user=self.viewer, song=self.song_blocked_artist)

        # Chặn 2 chiều với artist3 và dismiss song_pop_casual
        BlockList.objects.create(blocker=self.artist3, blocked=self.viewer)
        dismiss_recommendation(self.viewer, self.song_pop_casual.id)

        res = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res['source'], 'relisten_hybrid')
        returned_ids = [item['id'] for item in res['items']]

        self.assertEqual(returned_ids, [str(self.song_pop_fav.id)])
        self.assertTrue(res['items'][0]['is_liked'])
        self.assertEqual(res['items'][0]['my_rating'], 5)

        # Khi có bài mới được đăng, phải ưu tiên quay lại gợi ý bài mới ngay
        new_song = make_song('Brand New Pop', self.artist1, genre=self.pop, play_count=0)
        res_new = get_recommendations_for_user(self.viewer, page=1, page_size=10)
        self.assertEqual(res_new['source'], 'hybrid')
        self.assertEqual([item['id'] for item in res_new['items']], [str(new_song.id)])
