# chat/tests.py - File kiểm thử cho app chat và phát sự kiện Redis Pub/Sub (F1)
import json
from unittest.mock import MagicMock, patch

from django.test import Client, TestCase

from accounts.exceptions import ValidationError
from accounts.models import User
from chat import services
from chat.models import Conversation
from chat.validators import validate_message_content
from music_platform.realtime_bus import publish_room
from social.models import Follow


class ChatRealtimePublishTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            username='chat_user_a',
            email='chat_a@example.com',
            password='Password123',
        )
        self.user_b = User.objects.create_user(
            username='chat_user_b',
            email='chat_b@example.com',
            password='Password123',
        )
        Follow.objects.create(follower=self.user_a, following=self.user_b)
        Follow.objects.create(follower=self.user_b, following=self.user_a)
        self.conv = Conversation.objects.create()
        self.conv.participants.add(self.user_a, self.user_b)

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_create_message_publishes_chat_notification_via_redis_on_commit(self, mock_get_client):
        mock_redis = MagicMock()
        mock_get_client.return_value = mock_redis

        with self.captureOnCommitCallbacks(execute=True):
            msg = services.create_message(self.user_a, str(self.conv.id), {'content': 'Hello B'})

        self.assertEqual(msg.content, 'Hello B')
        mock_redis.publish.assert_called_once()
        channel, raw_payload = mock_redis.publish.call_args[0]
        self.assertEqual(channel, f'room:user_{self.user_b.id}')
        payload = json.loads(raw_payload)
        self.assertEqual(payload['message'], 'new_chat_message')
        self.assertIn('chat_user_a', payload['notification']['title'])

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_message_list_post_publishes_new_message_without_channels(self, mock_get_client):
        mock_redis = MagicMock()
        mock_get_client.return_value = mock_redis

        client = Client()
        client.force_login(self.user_a)

        with self.captureOnCommitCallbacks(execute=True):
            res = client.post(
                f'/api/v1/chat/conversations/{self.conv.id}/messages/',
                data=json.dumps({'content': 'API chat msg'}),
                content_type='application/json',
            )

        self.assertEqual(res.status_code, 201)
        body = res.json()
        self.assertTrue(body['success'])
        self.assertEqual(body['data']['content'], 'API chat msg')

        channels_called = [call[0][0] for call in mock_redis.publish.call_args_list]
        self.assertIn(f'room:user_{self.user_b.id}', channels_called)
        self.assertIn(f'room:chat_{self.conv.id}', channels_called)

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_publish_room_swallows_redis_errors(self, mock_get_client):
        mock_redis = MagicMock()
        mock_redis.publish.side_effect = ConnectionError('Redis down')
        mock_get_client.return_value = mock_redis

        # Không được ném ngoại lệ làm sập request HTTP
        publish_room('live_feed', {'type': 'reaction_update', 'data': {'post_id': '123'}})


class ChatValidationAndCspTests(TestCase):
    def test_rejects_non_cloudinary_or_xss_image_url(self):
        for bad_url in [
            'javascript:alert(1)',
            'http://res.cloudinary.com/demo/image/upload/x.png',
            'https://evil.com/x.png',
            'https://user:pass@res.cloudinary.com/demo/x.png',
            'data:text/html,<script>alert(1)</script>',
        ]:
            with self.assertRaises(ValidationError):
                validate_message_content('hello', bad_url)

    def test_rejects_oversized_chat_content(self):
        with self.assertRaises(ValidationError):
            validate_message_content('a' * 2001, None)

    def test_accepts_valid_cloudinary_https_image_url(self):
        validate_message_content('hello', 'https://res.cloudinary.com/demo/image/upload/v1/chat_images/a.png')

    def test_response_includes_csp_header(self):
        res = Client().get('/health/?type=liveness')
        self.assertEqual(res.status_code, 200)
        csp = res.headers.get('Content-Security-Policy', '')
        self.assertIn("object-src 'none'", csp)
        self.assertIn('https://res.cloudinary.com', csp)


class ChatCsrfProtectionTests(TestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(
            username='csrf_chat_a',
            email='csrf_chat_a@example.com',
            password='Password123',
        )
        self.user_b = User.objects.create_user(
            username='csrf_chat_b',
            email='csrf_chat_b@example.com',
            password='Password123',
        )
        Follow.objects.create(follower=self.user_a, following=self.user_b)
        Follow.objects.create(follower=self.user_b, following=self.user_a)
        self.conv = Conversation.objects.create()
        self.conv.participants.add(self.user_a, self.user_b)

    def test_post_endpoints_reject_missing_csrf_token(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user_a)

        res1 = client.post(
            '/api/v1/chat/conversations/',
            data=json.dumps({'target_user_id': str(self.user_b.id)}),
            content_type='application/json',
        )
        self.assertEqual(res1.status_code, 403)

        res2 = client.post(
            f'/api/v1/chat/conversations/{self.conv.id}/messages/',
            data=json.dumps({'content': 'No CSRF'}),
            content_type='application/json',
        )
        self.assertEqual(res2.status_code, 403)

        res3 = client.post('/api/v1/chat/upload-image/')
        self.assertEqual(res3.status_code, 403)

    @patch('music_platform.realtime_bus._get_redis_client')
    def test_post_message_succeeds_with_valid_csrf_token(self, mock_get_client):
        mock_get_client.return_value = MagicMock()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user_a)

        client.get('/api/v1/auth/csrf/')
        csrf_token = client.cookies['csrftoken'].value

        res = client.post(
            f'/api/v1/chat/conversations/{self.conv.id}/messages/',
            data=json.dumps({'content': 'With CSRF'}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(res.status_code, 201)
