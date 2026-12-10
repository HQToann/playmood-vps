# posts/tests.py - Unit tests cho app posts và phát sự kiện live_feed qua Redis Pub/Sub (F1)
import json
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.test import Client, TestCase

from accounts.models import User
from posts import services
from posts.models import Post


class PostsRealtimePublishTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            username='post_author',
            email='post_author@example.com',
            password='Password123',
        )
        self.other = User.objects.create_user(
            username='post_other',
            email='post_other@example.com',
            password='Password123',
        )
        self.post = Post.objects.create(author=self.author, content='Bài viết test')

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_toggle_reaction_publishes_live_feed_via_redis_on_commit(self, mock_get_client):
        mock_redis = MagicMock()
        mock_get_client.return_value = mock_redis

        with self.captureOnCommitCallbacks(execute=True):
            res = services.toggle_reaction(self.other, str(self.post.id), 'LOVE')

        self.assertEqual(res['action'], 'added')
        self.assertEqual(res['reaction'], 'LOVE')

        feed_calls = [c[0] for c in mock_redis.publish.call_args_list if c[0][0] == 'room:live_feed']
        self.assertEqual(len(feed_calls), 1)
        payload = json.loads(feed_calls[0][1])
        self.assertEqual(payload['type'], 'reaction_update')
        self.assertEqual(payload['data']['post_id'], str(self.post.id))
        self.assertEqual(payload['data']['reactions_count'], 1)
        self.assertEqual(payload['data']['top_reactions'], ['LOVE'])

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_create_comment_publishes_live_feed_via_redis_on_commit(self, mock_get_client):
        mock_redis = MagicMock()
        mock_get_client.return_value = mock_redis

        with self.captureOnCommitCallbacks(execute=True):
            comment = services.create_comment(self.other, str(self.post.id), 'Bình luận hay quá')

        self.assertEqual(comment.content, 'Bình luận hay quá')
        feed_calls = [c[0] for c in mock_redis.publish.call_args_list if c[0][0] == 'room:live_feed']
        self.assertEqual(len(feed_calls), 1)
        payload = json.loads(feed_calls[0][1])
        self.assertEqual(payload['type'], 'new_comment')
        self.assertEqual(payload['data']['id'], str(comment.id))
        self.assertEqual(payload['data']['post_id'], str(self.post.id))

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_rolled_back_transaction_does_not_publish_to_redis(self, mock_get_client):
        mock_redis = MagicMock()
        mock_get_client.return_value = mock_redis

        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    services.toggle_reaction(self.other, str(self.post.id), 'LIKE')
                    raise RuntimeError('Simulated DB rollback')
            except RuntimeError:
                pass

        feed_calls = [c[0] for c in mock_redis.publish.call_args_list if c[0][0] == 'room:live_feed']
        self.assertEqual(len(feed_calls), 0)


class PostsCsrfAndAuthValidatorsTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(
            username='csrf_post_author',
            email='csrf_post_author@example.com',
            password='Password123',
        )
        self.post = Post.objects.create(author=self.author, content='Post CSRF test')

    def test_posts_write_endpoints_reject_missing_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.author)

        self.assertEqual(
            client.post('/api/v1/posts/', {'content': 'No CSRF'}).status_code,
            403,
        )
        self.assertEqual(
            client.post(
                f'/api/v1/posts/{self.post.id}/react/',
                data=json.dumps({'reaction_type': 'LIKE'}),
                content_type='application/json',
            ).status_code,
            403,
        )
        self.assertEqual(
            client.post(
                f'/api/v1/posts/{self.post.id}/comments/',
                data=json.dumps({'content': 'No CSRF'}),
                content_type='application/json',
            ).status_code,
            403,
        )
        self.assertEqual(
            client.put(
                f'/api/v1/posts/{self.post.id}/',
                data=json.dumps({'content': 'Edited'}),
                content_type='application/json',
            ).status_code,
            403,
        )
        self.assertEqual(
            client.delete(f'/api/v1/posts/{self.post.id}/').status_code,
            403,
        )
        self.assertEqual(
            client.post(f'/api/v1/posts/{self.post.id}/pin/').status_code,
            403,
        )

    def test_posts_create_succeeds_with_valid_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.author)

        client.get('/api/v1/auth/csrf/')
        csrf_token = client.cookies['csrftoken'].value

        res = client.post(
            '/api/v1/posts/',
            {'content': 'Valid CSRF post'},
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['success'])

    def test_auth_password_validators_enabled(self):
        self.assertEqual(len(settings.AUTH_PASSWORD_VALIDATORS), 4)
        with self.assertRaises(DjangoValidationError):
            validate_password('123456', user=self.author)
