# accounts/tests.py - Unit tests cho models, validators, selectors, services và views của app accounts
"""
accounts/tests.py
Unit tests cho app accounts — Tuần 1.

Chạy tests:
    python manage.py test accounts --verbosity=2

Coverage:
  - Validators: register, login, update_profile, change_password
  - Services: register_user, login_user, update_profile, toggle_block
  - Selectors: get_user_by_id, is_blocked, get_public_profile
  - Auth Views: CSRF, Register, Login, Logout, Me
  - Account Views: MyProfile, Avatar, Privacy, PublicProfile, Block
  - Decorator: require_auth, require_artist, require_admin

Dùng django.test.TestCase (transaction rollback sau mỗi test).
Dùng Client tích hợp sẵn để test HTTP flow đầy đủ.
"""

import json
import uuid
from io import BytesIO
from unittest.mock import patch, MagicMock
from PIL import Image

from django.test import TestCase, Client
from django.contrib.auth import SESSION_KEY

from accounts.models import User, BlockList
from accounts.validators import (
    validate_register,
    validate_login,
    validate_change_password,
)
from accounts.services import (
    register_user,
    toggle_block,
)
from accounts.selectors import (
    get_user_by_id,
    get_user_by_email,
    is_blocked,
    get_public_profile,
    check_email_exists,
)
from accounts.exceptions import (
    ValidationError,
    AlreadyExists,
    NotFound,
)
from music_platform.sanitize import sanitize_text, sanitize_url


# Helpers

def make_user(username='testuser', email='test@example.com', password='Test1234', role='user', **kwargs):
    """Factory tạo User cho test."""
    return User.objects.create_user(
        username=username,
        email=email,
        password=password,
        role=role,
        **kwargs,
    )


def make_image_file(name='test.jpg', fmt='JPEG', size=(100, 100)):
    """Tạo InMemoryUploadedFile giả lập ảnh upload."""
    from django.core.files.uploadedfile import InMemoryUploadedFile
    buf = BytesIO()
    img = Image.new('RGB', size, color=(255, 0, 0))
    img.save(buf, format=fmt)
    buf.seek(0)
    return InMemoryUploadedFile(
        file=buf,
        field_name='avatar',
        name=name,
        content_type='image/jpeg',
        size=buf.getbuffer().nbytes,
        charset=None,
    )


def get_csrf_token(client):
    """Lấy CSRF token từ cookie sau khi gọi /api/v1/auth/csrf/."""
    client.get('/api/v1/auth/csrf/')
    return client.cookies.get('csrftoken', MagicMock(value='')).value


# SANITIZE TESTS

class SanitizeTextTest(TestCase):
    """Test input sanitization — Fix R12."""

    def test_strips_script_tag(self):
        result = sanitize_text('<script>alert("xss")</script>Hello')
        self.assertEqual(result, 'Hello')

    def test_strips_html_tags(self):
        result = sanitize_text('<b>Bold</b> and <i>italic</i>')
        self.assertEqual(result, 'Bold and italic')

    def test_empty_string(self):
        self.assertEqual(sanitize_text(''), '')

    def test_none_returns_empty(self):
        self.assertEqual(sanitize_text(None), '')

    def test_plain_text_unchanged(self):
        text = 'Xin chào, đây là văn bản thường!'
        self.assertEqual(sanitize_text(text), text)

    def test_strips_onclick(self):
        result = sanitize_text('<div onclick="evil()">text</div>')
        self.assertEqual(result, 'text')

    def test_sanitize_url_valid(self):
        self.assertEqual(sanitize_url('https://example.com'), 'https://example.com')

    def test_sanitize_url_invalid(self):
        with self.assertRaises(ValueError):
            sanitize_url('javascript:alert(1)')

    def test_sanitize_url_empty(self):
        self.assertEqual(sanitize_url(''), '')


# VALIDATOR TESTS

class ValidateRegisterTest(TestCase):

    def test_valid_data(self):
        data = {'username': 'john_doe', 'email': 'john@example.com', 'password': 'Test1234'}
        result = validate_register(data)
        self.assertEqual(result['email'], 'john@example.com')
        self.assertEqual(result['username'], 'john_doe')

    def test_email_lowercased(self):
        data = {'username': 'user', 'email': 'JOHN@EXAMPLE.COM', 'password': 'Test1234'}
        result = validate_register(data)
        self.assertEqual(result['email'], 'john@example.com')

    def test_missing_username(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'email': 'a@b.com', 'password': 'Test1234'})
        self.assertIn('username', ctx.exception.fields)

    def test_username_too_short(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'ab', 'email': 'a@b.com', 'password': 'Test1234'})
        self.assertIn('username', ctx.exception.fields)

    def test_invalid_username_chars(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'user name!', 'email': 'a@b.com', 'password': 'Test1234'})
        self.assertIn('username', ctx.exception.fields)

    def test_invalid_email(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'user', 'email': 'notanemail', 'password': 'Test1234'})
        self.assertIn('email', ctx.exception.fields)

    def test_password_too_short(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'user', 'email': 'a@b.com', 'password': 'Abc1'})
        self.assertIn('password', ctx.exception.fields)

    def test_weak_password_no_uppercase(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'user', 'email': 'a@b.com', 'password': 'test1234'})
        self.assertIn('password', ctx.exception.fields)

    def test_weak_password_no_digit(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': 'user', 'email': 'a@b.com', 'password': 'TestPass'})
        self.assertIn('password', ctx.exception.fields)

    def test_multiple_errors_at_once(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_register({'username': '', 'email': 'bad', 'password': '123'})
        fields = ctx.exception.fields
        self.assertIn('username', fields)
        self.assertIn('email', fields)
        self.assertIn('password', fields)


class ValidateLoginTest(TestCase):

    def test_valid_data(self):
        result = validate_login({'email': 'user@example.com', 'password': 'pass'})
        self.assertEqual(result['email'], 'user@example.com')

    def test_missing_email(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_login({'password': 'pass'})
        self.assertIn('email', ctx.exception.fields)

    def test_missing_password(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_login({'email': 'a@b.com'})
        self.assertIn('password', ctx.exception.fields)


class ValidateChangePasswordTest(TestCase):

    def test_valid(self):
        data = {
            'old_password': 'OldPass1',
            'new_password': 'NewPass2',
            'confirm_password': 'NewPass2',
        }
        result = validate_change_password(data)
        self.assertEqual(result['new_password'], 'NewPass2')

    def test_confirm_mismatch(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_change_password({
                'old_password': 'OldPass1',
                'new_password': 'NewPass2',
                'confirm_password': 'WrongPass',
            })
        self.assertIn('confirm_password', ctx.exception.fields)

    def test_same_as_old(self):
        with self.assertRaises(ValidationError) as ctx:
            validate_change_password({
                'old_password': 'SamePass1',
                'new_password': 'SamePass1',
                'confirm_password': 'SamePass1',
            })
        self.assertIn('new_password', ctx.exception.fields)


# SELECTOR TESTS

class SelectorsTest(TestCase):

    def setUp(self):
        self.user_a = make_user('alice', 'alice@example.com', 'Alice1234')
        self.user_b = make_user('bob',   'bob@example.com',   'Bob12345')

    def test_get_user_by_id_found(self):
        user = get_user_by_id(self.user_a.id)
        self.assertEqual(user.username, 'alice')

    def test_get_user_by_id_not_found(self):
        with self.assertRaises(NotFound):
            get_user_by_id(uuid.uuid4())

    def test_get_user_by_id_inactive(self):
        self.user_a.is_active = False
        self.user_a.save()
        with self.assertRaises(NotFound):
            get_user_by_id(self.user_a.id)

    def test_get_user_by_email_found(self):
        user = get_user_by_email('alice@example.com')
        self.assertIsNotNone(user)
        self.assertEqual(user.username, 'alice')

    def test_get_user_by_email_not_found(self):
        self.assertIsNone(get_user_by_email('nobody@example.com'))

    def test_check_email_exists_true(self):
        self.assertTrue(check_email_exists('alice@example.com'))

    def test_check_email_exists_false(self):
        self.assertFalse(check_email_exists('new@example.com'))

    def test_is_blocked_false(self):
        """Khi chưa block, is_blocked phải trả False."""
        self.assertFalse(is_blocked(self.user_b.id, self.user_a.id))

    def test_is_blocked_true(self):
        """A block B → is_blocked(viewer=B, target=A) = True."""
        BlockList.objects.create(blocker=self.user_a, blocked=self.user_b)
        self.assertTrue(is_blocked(viewer_id=self.user_b.id, target_id=self.user_a.id))

    def test_get_public_profile_blocked_returns_404(self):
        """Người bị block xem profile của người block → NotFound (Fix R10)."""
        BlockList.objects.create(blocker=self.user_a, blocked=self.user_b)
        with self.assertRaises(NotFound):
            get_public_profile(self.user_a.id, viewer=self.user_b)

    def test_get_public_profile_not_blocked(self):
        """Người không bị block xem profile bình thường."""
        user = get_public_profile(self.user_a.id, viewer=self.user_b)
        self.assertEqual(user.username, 'alice')


# SERVICE TESTS

class RegisterServiceTest(TestCase):

    def test_register_success(self):
        data = {'username': 'newuser', 'email': 'new@example.com', 'password': 'Test1234'}
        user = register_user(data)
        self.assertEqual(user.email, 'new@example.com')
        self.assertEqual(user.role, 'user')
        self.assertTrue(user.is_active)
        # Password phải được hash
        self.assertTrue(user.check_password('Test1234'))
        self.assertNotEqual(user.password, 'Test1234')

    def test_register_duplicate_email(self):
        make_user('user1', 'dup@example.com')
        with self.assertRaises(AlreadyExists):
            register_user({'username': 'user2', 'email': 'dup@example.com', 'password': 'Test1234'})

    def test_register_duplicate_username(self):
        make_user('dupname', 'first@example.com')
        with self.assertRaises(AlreadyExists):
            register_user({'username': 'dupname', 'email': 'second@example.com', 'password': 'Test1234'})


class ToggleBlockServiceTest(TestCase):

    def setUp(self):
        self.blocker = make_user('blocker', 'blocker@example.com')
        self.target  = make_user('target',  'target@example.com')

    def test_block_first_time(self):
        result = toggle_block(self.blocker, self.target.id)
        self.assertEqual(result['action'], 'blocked')
        self.assertTrue(BlockList.objects.filter(blocker=self.blocker, blocked=self.target).exists())

    def test_unblock_second_time(self):
        BlockList.objects.create(blocker=self.blocker, blocked=self.target)
        result = toggle_block(self.blocker, self.target.id)
        self.assertEqual(result['action'], 'unblocked')
        self.assertFalse(BlockList.objects.filter(blocker=self.blocker, blocked=self.target).exists())

    def test_cannot_block_self(self):
        with self.assertRaises(ValidationError):
            toggle_block(self.blocker, self.blocker.id)

    def test_block_nonexistent_user(self):
        with self.assertRaises(NotFound):
            toggle_block(self.blocker, uuid.uuid4())


# VIEW TESTS (HTTP Integration)

class CsrfViewTest(TestCase):

    def test_csrf_cookie_set(self):
        client = Client(enforce_csrf_checks=False)
        response = client.get('/api/v1/auth/csrf/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])


class RegisterViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)

    def test_register_success(self):
        response = self.client.post(
            '/api/v1/auth/register/',
            data=json.dumps({'username': 'newuser', 'email': 'new@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['data']['username'], 'newuser')
        self.assertIn('email', data['data'])   # include_private=True cho chính user

    def test_register_duplicate_email(self):
        make_user('existing', 'dup@example.com')
        response = self.client.post(
            '/api/v1/auth/register/',
            data=json.dumps({'username': 'newname', 'email': 'dup@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 409)

    def test_register_validation_error(self):
        response = self.client.post(
            '/api/v1/auth/register/',
            data=json.dumps({'username': '', 'email': 'bad', 'password': '123'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)
        data = response.json()
        self.assertFalse(data['success'])
        self.assertEqual(data['error']['code'], 'VALIDATION_ERROR')
        self.assertIn('fields', data['error'])

    def test_register_missing_body(self):
        response = self.client.post(
            '/api/v1/auth/register/',
            data='{}',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)


class LoginViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('loginuser', 'login@example.com', 'Test1234')

    def test_login_success(self):
        response = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'login@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['data']['username'], 'loginuser')
        # Session phải được tạo
        self.assertIn(SESSION_KEY, self.client.session)

    def test_login_wrong_password(self):
        response = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'login@example.com', 'password': 'WrongPass'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 401)

    def test_login_wrong_email(self):
        response = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'nobody@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 401)

    def test_login_inactive_account(self):
        self.user.is_active = False
        self.user.save()
        response = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'login@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 403)


class LogoutViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('logoutuser', 'logout@example.com', 'Test1234')

    def _login(self):
        self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'logout@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )

    def test_logout_success(self):
        self._login()
        response = self.client.post('/api/v1/auth/logout/', content_type='application/json')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])

    def test_logout_requires_auth(self):
        response = self.client.post('/api/v1/auth/logout/', content_type='application/json')
        self.assertEqual(response.status_code, 401)


class MeAuthViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('meuser', 'me@example.com', 'Test1234')

    def test_me_authenticated(self):
        self.client.force_login(self.user)
        response = self.client.get('/api/v1/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['data']['username'], 'meuser')

    def test_me_unauthenticated(self):
        response = self.client.get('/api/v1/auth/me/')
        self.assertEqual(response.status_code, 401)


class MyProfileViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('profileuser', 'profile@example.com', 'Test1234')
        self.client.force_login(self.user)

    def test_get_my_profile(self):
        response = self.client.get('/api/v1/accounts/me/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])

    def test_patch_username(self):
        response = self.client.patch(
            '/api/v1/accounts/me/',
            data=json.dumps({'username': 'New Name'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'New Name')

    def test_patch_sanitizes_xss(self):
        """Bio với XSS phải được sanitize trước khi lưu (Fix R12)."""
        response = self.client.patch(
            '/api/v1/accounts/me/',
            data=json.dumps({'bio': '<script>alert(1)</script>Normal bio'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.bio, 'Normal bio')

    def test_patch_requires_auth(self):
        self.client.logout()
        response = self.client.patch(
            '/api/v1/accounts/me/',
            data=json.dumps({'username': 'X'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 401)


class PrivacyViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('privacyuser', 'privacy@example.com', 'Test1234')
        self.client.force_login(self.user)

    def test_set_private(self):
        response = self.client.patch(
            '/api/v1/accounts/me/privacy/',
            data=json.dumps({'is_private': True}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_private)

    def test_invalid_value(self):
        response = self.client.patch(
            '/api/v1/accounts/me/privacy/',
            data=json.dumps({'is_private': 'yes'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)


class PublicProfileViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.alice = make_user('alice', 'alice@example.com', 'Test1234')
        self.bob   = make_user('bob',   'bob@example.com',   'Test1234')

    def test_view_public_profile(self):
        response = self.client.get(f'/api/v1/accounts/users/{self.alice.id}/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        # Email không được trả cho người xem public
        self.assertNotIn('email', data['data'])

    def test_blocked_user_sees_404(self):
        """B bị A block → B xem profile A → 404 (Fix R10)."""
        BlockList.objects.create(blocker=self.alice, blocked=self.bob)
        self.client.force_login(self.bob)
        response = self.client.get(f'/api/v1/accounts/users/{self.alice.id}/')
        self.assertEqual(response.status_code, 404)

    def test_nonexistent_user(self):
        response = self.client.get(f'/api/v1/accounts/users/{uuid.uuid4()}/')
        self.assertEqual(response.status_code, 404)


class BlockViewTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.alice = make_user('alice_b', 'alice_b@example.com', 'Test1234')
        self.bob   = make_user('bob_b',   'bob_b@example.com',   'Test1234')
        self.client.force_login(self.alice)

    def test_block_user(self):
        response = self.client.post(
            f'/api/v1/accounts/users/{self.bob.id}/block/',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['data']['action'], 'blocked')
        self.assertTrue(BlockList.objects.filter(blocker=self.alice, blocked=self.bob).exists())

    def test_unblock_user(self):
        BlockList.objects.create(blocker=self.alice, blocked=self.bob)
        response = self.client.post(
            f'/api/v1/accounts/users/{self.bob.id}/block/',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['data']['action'], 'unblocked')

    def test_requires_auth(self):
        self.client.logout()
        response = self.client.post(
            f'/api/v1/accounts/users/{self.bob.id}/block/',
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 401)


# DECORATOR TESTS

class DecoratorTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)

    def test_require_auth_unauthenticated(self):
        """Endpoint auth-required trả 401 khi chưa đăng nhập."""
        response = self.client.get('/api/v1/accounts/me/')
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()['error']['code'], 'AUTH_REQUIRED')

    def test_require_auth_inactive(self):
        """
        Tài khoản bị khóa mid-session trả 401/403.

        Django behavior: ModelBackend.get_user() trả None cho inactive user
        → session bị invalidate → request.user = AnonymousUser → 401.
        Cả hai response code đều là behavior đúng trong các tình huống khác nhau.
        """
        user = make_user('inactive_u', 'inactive@example.com', 'Test1234')
        # Login bình thường trước
        self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'inactive@example.com', 'password': 'Test1234'}),
            content_type='application/json',
        )
        # Deactivate mid-session (simulate admin action)
        User.objects.filter(pk=user.pk).update(is_active=False)
        # Gọi với session cũ → Django invalidate → 401 hoặc 403
        response = self.client.get('/api/v1/accounts/me/')
        self.assertIn(response.status_code, [401, 403])
        self.assertIn(response.json()['error']['code'], ['AUTH_REQUIRED', 'ACCOUNT_INACTIVE'])

    def test_require_admin_as_regular_user(self):
        """User thường gọi admin endpoint trả 403 ADMIN_ONLY."""
        user = make_user('regular', 'regular@example.com', 'Test1234', role='user')
        self.client.force_login(user)
        response = self.client.get('/api/v1/accounts/admin/verifications/')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error']['code'], 'ADMIN_ONLY')

    def test_require_admin_as_admin(self):
        """Admin gọi admin endpoint thành công."""
        admin = make_user('adminuser', 'admin@example.com', 'Test1234', role='admin')
        self.client.force_login(admin)
        response = self.client.get('/api/v1/accounts/admin/verifications/')
        self.assertEqual(response.status_code, 200)


# USER MODEL TESTS

class UserModelTest(TestCase):

    def test_uuid_primary_key(self):
        user = make_user('uuidtest', 'uuid@example.com')
        self.assertIsInstance(user.id, uuid.UUID)

    def test_default_role_is_user(self):
        user = make_user('roletest', 'role@example.com')
        self.assertEqual(user.role, 'user')

    def test_get_display_name_fallback(self):
        user = make_user('fallback', 'fallback@example.com')
        self.assertEqual(user.get_display_name(), 'fallback')

    def test_get_display_name_set(self):
        user = make_user('withname', 'withname@example.com')
        user.username = 'Real Name'
        self.assertEqual(user.get_display_name(), 'Real Name')

    def test_to_dict_excludes_email_by_default(self):
        user = make_user('dicttest', 'dict@example.com')
        d = user.to_dict(include_private=False)
        self.assertNotIn('email', d)
        self.assertIn('username', d)

    def test_to_dict_includes_email_when_private(self):
        user = make_user('dictprivate', 'dictprivate@example.com')
        d = user.to_dict(include_private=True)
        self.assertIn('email', d)

    def test_password_is_hashed(self):
        user = make_user('hashtest', 'hash@example.com', 'MyPass123')
        self.assertNotEqual(user.password, 'MyPass123')
        self.assertTrue(user.check_password('MyPass123'))


# S5: SESSION REVOCATION TESTS

class SessionRevocationTest(TestCase):

    def setUp(self):
        self.user = make_user('revoketest', 'revoke@example.com', 'OldPass123!')
        self.other_user = make_user('otheruser', 'other@example.com', 'OtherPass123!')

    def _login_new_client(self, email: str, password: str) -> Client:
        c = Client(enforce_csrf_checks=False)
        res = c.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': email, 'password': password}),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)
        return c

    def test_change_password_revokes_other_sessions_and_keeps_current(self):
        from django.contrib.sessions.models import Session

        client_current = self._login_new_client('revoke@example.com', 'OldPass123!')
        client_other_tab = self._login_new_client('revoke@example.com', 'OldPass123!')
        client_bystander = self._login_new_client('other@example.com', 'OtherPass123!')

        other_tab_key = client_other_tab.session.session_key
        bystander_key = client_bystander.session.session_key

        res = client_current.post(
            '/api/v1/auth/password/change/',
            data=json.dumps({
                'old_password': 'OldPass123!',
                'new_password': 'NewPass456!',
                'confirm_password': 'NewPass456!',
            }),
            content_type='application/json',
        )
        self.assertEqual(res.status_code, 200)

        # Phiên hiện tại vẫn hợp lệ
        self.assertEqual(client_current.get('/api/v1/accounts/me/').status_code, 200)
        # Phiên khác của cùng user đã bị xóa khỏi django_session và trả 401
        self.assertFalse(Session.objects.filter(session_key=other_tab_key).exists())
        self.assertEqual(client_other_tab.get('/api/v1/accounts/me/').status_code, 401)
        # Phiên của user khác không bị ảnh hưởng
        self.assertTrue(Session.objects.filter(session_key=bystander_key).exists())

    def test_confirm_password_reset_revokes_all_sessions(self):
        from django.contrib.sessions.models import Session
        from accounts.models import PasswordResetToken
        from accounts.services import confirm_password_reset

        c1 = self._login_new_client('revoke@example.com', 'OldPass123!')
        c2 = self._login_new_client('revoke@example.com', 'OldPass123!')
        k1, k2 = c1.session.session_key, c2.session.session_key

        reset_token = PasswordResetToken.generate_for(self.user)
        confirm_password_reset({'token': reset_token.raw_token, 'new_password': 'ResetPass789!'})

        self.assertFalse(Session.objects.filter(session_key__in=[k1, k2]).exists())
        self.assertEqual(c1.get('/api/v1/accounts/me/').status_code, 401)
        self.assertEqual(c2.get('/api/v1/accounts/me/').status_code, 401)

    def test_deactivating_user_revokes_all_sessions_via_signal(self):
        from django.contrib.sessions.models import Session

        c = self._login_new_client('revoke@example.com', 'OldPass123!')
        key = c.session.session_key
        self.assertTrue(Session.objects.filter(session_key=key).exists())

        self.user.is_active = False
        self.user.save(update_fields=['is_active'])

        self.assertFalse(Session.objects.filter(session_key=key).exists())
        self.assertIn(c.get('/api/v1/accounts/me/').status_code, [401, 403])


# S6: RATE LIMIT, INACTIVE ACCOUNT ENUMERATION & ADMIN URL HARDENING TESTS

class AuthSecurityAndRateLimitTest(TestCase):

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        self.client = Client(enforce_csrf_checks=False)
        self.inactive_user = make_user('locked_u', 'locked@example.com', 'RightPass123!')
        self.inactive_user.is_active = False
        self.inactive_user.save(update_fields=['is_active'])

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def test_wrong_password_on_inactive_account_matches_nonexistent_email_response(self):
        res_unknown = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'missing@example.com', 'password': 'WrongPassword1!'}),
            content_type='application/json',
        )
        res_locked_wrong_pw = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'locked@example.com', 'password': 'WrongPassword1!'}),
            content_type='application/json',
        )
        self.assertEqual(res_unknown.status_code, 401)
        self.assertEqual(res_locked_wrong_pw.status_code, 401)
        self.assertEqual(res_unknown.json(), res_locked_wrong_pw.json())

        # Chỉ khi nhập đúng mật khẩu mới báo ACCOUNT_INACTIVE (403)
        res_locked_right_pw = self.client.post(
            '/api/v1/auth/login/',
            data=json.dumps({'email': 'locked@example.com', 'password': 'RightPass123!'}),
            content_type='application/json',
        )
        self.assertEqual(res_locked_right_pw.status_code, 403)
        self.assertEqual(res_locked_right_pw.json()['error']['code'], 'ACCOUNT_INACTIVE')

    def test_login_ratelimit_returns_429_and_respects_cf_connecting_ip(self):
        from django.test import override_settings

        with override_settings(RATELIMIT_ENABLE=True), \
             patch('django_ratelimit.core.time.time', return_value=1700000000.0):
            for _ in range(10):
                res = self.client.post(
                    '/api/v1/auth/login/',
                    data=json.dumps({'email': 'missing@example.com', 'password': 'BadPass1!'}),
                    content_type='application/json',
                    HTTP_CF_CONNECTING_IP='203.0.113.10',
                )
                self.assertEqual(res.status_code, 401)

            blocked = self.client.post(
                '/api/v1/auth/login/',
                data=json.dumps({'email': 'missing@example.com', 'password': 'BadPass1!'}),
                content_type='application/json',
                HTTP_CF_CONNECTING_IP='203.0.113.10',
            )
            self.assertEqual(blocked.status_code, 429)
            self.assertEqual(blocked.json()['error']['code'], 'RATE_LIMITED')

            # IP khác không bị ảnh hưởng bởi giới hạn của 203.0.113.10
            other_ip = self.client.post(
                '/api/v1/auth/login/',
                data=json.dumps({'email': 'missing@example.com', 'password': 'BadPass1!'}),
                content_type='application/json',
                HTTP_CF_CONNECTING_IP='203.0.113.11',
            )
            self.assertEqual(other_ip.status_code, 401)

    def test_register_and_password_reset_ratelimits_return_429(self):
        from django.test import override_settings

        with override_settings(RATELIMIT_ENABLE=True), \
             patch('django_ratelimit.core.time.time', return_value=1700000000.0):
            for i in range(5):
                res = self.client.post(
                    '/api/v1/auth/register/',
                    data=json.dumps({'username': '', 'email': f'u{i}@bad', 'password': '123'}),
                    content_type='application/json',
                    HTTP_CF_CONNECTING_IP='203.0.113.20',
                )
                self.assertEqual(res.status_code, 400)
            reg_429 = self.client.post(
                '/api/v1/auth/register/',
                data=json.dumps({'username': '', 'email': 'u6@bad', 'password': '123'}),
                content_type='application/json',
                HTTP_CF_CONNECTING_IP='203.0.113.20',
            )
            self.assertEqual(reg_429.status_code, 429)

            for _ in range(5):
                res = self.client.post(
                    '/api/v1/auth/password/reset/request/',
                    data=json.dumps({'email': 'nobody@example.com'}),
                    content_type='application/json',
                    HTTP_CF_CONNECTING_IP='203.0.113.21',
                )
                self.assertEqual(res.status_code, 200)
            req_429 = self.client.post(
                '/api/v1/auth/password/reset/request/',
                data=json.dumps({'email': 'nobody@example.com'}),
                content_type='application/json',
                HTTP_CF_CONNECTING_IP='203.0.113.21',
            )
            self.assertEqual(req_429.status_code, 429)

            for _ in range(10):
                res = self.client.post(
                    '/api/v1/auth/password/reset/confirm/',
                    data=json.dumps({'token': 'invalid-token', 'new_password': 'StrongPass123!'}),
                    content_type='application/json',
                    HTTP_CF_CONNECTING_IP='203.0.113.22',
                )
                self.assertEqual(res.status_code, 400)
            conf_429 = self.client.post(
                '/api/v1/auth/password/reset/confirm/',
                data=json.dumps({'token': 'invalid-token', 'new_password': 'StrongPass123!'}),
                content_type='application/json',
                HTTP_CF_CONNECTING_IP='203.0.113.22',
            )
            self.assertEqual(conf_429.status_code, 429)

    def test_ratelimit_fails_open_when_cache_raises(self):
        from django.test import override_settings

        with override_settings(RATELIMIT_ENABLE=True), \
             patch('utils.ratelimit_helpers.is_ratelimited', side_effect=ConnectionError('Redis down')):
            res = self.client.post(
                '/api/v1/auth/login/',
                data=json.dumps({'email': 'missing@example.com', 'password': 'BadPass1!'}),
                content_type='application/json',
            )
            self.assertEqual(res.status_code, 401)

    def test_custom_admin_url_path_hides_default_admin_route(self):
        import importlib
        from django.test import override_settings
        from django.urls import clear_url_caches
        import music_platform.urls as root_urls

        with override_settings(ADMIN_URL_PATH='ops-portal-secret/', ADMIN_ENABLED=True):
            importlib.reload(root_urls)
            clear_url_caches()
            try:
                res_default = self.client.get('/admin/')
                self.assertEqual(res_default.status_code, 404)

                res_custom = self.client.get('/ops-portal-secret/login/')
                self.assertEqual(res_custom.status_code, 200)
            finally:
                importlib.reload(root_urls)
                clear_url_caches()

# 2.9: CODE CLEANLINESS & HARDENING TESTS

class CleanlinessSecurityTest(TestCase):

    def setUp(self):
        self.client = Client(enforce_csrf_checks=False)
        self.user = make_user('cleanu', 'clean@example.com', 'TestPass123!')

    def test_password_reset_token_stored_hashed_and_uses_first_frontend_url(self):
        from django.test import override_settings
        from accounts.models import PasswordResetToken
        from accounts.selectors import get_reset_token_by_value
        from accounts.services import request_password_reset

        with override_settings(FRONTEND_URL='https://playmood.vn/, https://www.playmood.vn'), \
             patch('django.core.mail.send_mail') as mock_send:
            request_password_reset({'email': 'clean@example.com'})

        mock_send.assert_called_once()
        body = mock_send.call_args.kwargs['message']
        self.assertIn('https://playmood.vn/auth/reset-password/?token=', body)
        self.assertNotIn('www.playmood.vn', body)

        token_line = [line for line in body.splitlines() if 'reset-password/?token=' in line][0]
        raw_token = token_line.split('token=', 1)[1].strip()

        db_record = PasswordResetToken.objects.get(user=self.user)
        self.assertNotEqual(db_record.token, raw_token)
        self.assertEqual(db_record.token, PasswordResetToken.hash_token(raw_token))
        self.assertIsNotNone(get_reset_token_by_value(raw_token))
        self.assertIsNone(get_reset_token_by_value(db_record.token))

    def test_upload_image_verifies_pillow_and_size_limit(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from utils.image_validator import validate_uploaded_image
        from accounts.exceptions import ValidationError as AppValidationError

        valid_img = make_image_file(name='valid.jpg', fmt='JPEG', size=(16, 16))
        self.assertEqual(validate_uploaded_image(valid_img), 'jpg')

        fake_jpeg = SimpleUploadedFile('evil.jpg', b'<script>alert(1)</script>', content_type='image/jpeg')
        with self.assertRaises(AppValidationError):
            validate_uploaded_image(fake_jpeg)

        self.client.force_login(self.user)
        res_chat = self.client.post('/api/v1/chat/upload-image/', {'image': fake_jpeg})
        self.assertEqual(res_chat.status_code, 400)
        self.assertEqual(res_chat.json()['error']['code'], 'VALIDATION_ERROR')

        # Giả lập file > 5MB để kiểm tra giới hạn kích thước phía server
        oversized = make_image_file(name='big.jpg', fmt='JPEG', size=(16, 16))
        oversized.size = 6 * 1024 * 1024
        with self.assertRaises(AppValidationError):
            validate_uploaded_image(oversized)

        res_posts = self.client.post(
            '/api/v1/posts/',
            {'content': 'post with bad image', 'images': SimpleUploadedFile('bad.png', b'not-an-image', content_type='image/png')},
        )
        self.assertEqual(res_posts.status_code, 400)
        self.assertEqual(res_posts.json()['error']['code'], 'VALIDATION_ERROR')

    def test_shared_handle_exception_hides_raw_internal_error(self):
        from utils.exceptions import handle_exception

        res = handle_exception(RuntimeError('sensitive postgres connection string'))
        self.assertEqual(res.status_code, 500)
        payload = json.loads(res.content)
        self.assertEqual(payload['error']['code'], 'SERVER_ERROR')
        self.assertNotIn('sensitive postgres connection string', payload['error']['message'])

    def test_prod_https_defaults_and_http_toggle(self):
        import importlib
        import os
        import sys

        env_defaults = {
            'SECRET_KEY': 'test-secret-key',
            'ALLOWED_HOSTS': 'localhost',
            'CSRF_TRUSTED_ORIGINS': 'https://playmood.example',
            'FRONTEND_URL': 'https://playmood.example',
            'CORS_ALLOWED_ORIGINS': 'https://playmood.example',
            'KAFKA_ENABLED': 'False',
            'KAFKA_BOOTSTRAP_SERVERS': 'localhost:9092',
            'CLOUDINARY_PREFIX': 'playmood',
            'SESSION_COOKIE_AGE': '86400',
            'RESEND_API_KEY': 'dummy',
            'DEFAULT_FROM_EMAIL': 'noreply@playmood.local',
            'RATELIMIT_ENABLE': 'True',
        }
        try:
            with patch.dict(os.environ, {**env_defaults, 'HTTPS_ENABLED': 'True'}, clear=False):
                sys.modules.pop('music_platform.settings.prod', None)
                prod_https = importlib.import_module('music_platform.settings.prod')
                self.assertTrue(prod_https.SESSION_COOKIE_SECURE)
                self.assertTrue(prod_https.CSRF_COOKIE_SECURE)
                self.assertEqual(prod_https.SECURE_HSTS_SECONDS, 31536000)
                self.assertEqual(prod_https.SECURE_PROXY_SSL_HEADER, ('HTTP_X_FORWARDED_PROTO', 'https'))
                self.assertIn(r'^health/$', prod_https.SECURE_REDIRECT_EXEMPT)

            with patch.dict(os.environ, {**env_defaults, 'HTTPS_ENABLED': 'False'}, clear=False):
                sys.modules.pop('music_platform.settings.prod', None)
                prod_http = importlib.import_module('music_platform.settings.prod')
                self.assertFalse(prod_http.SESSION_COOKIE_SECURE)
                self.assertFalse(prod_http.CSRF_COOKIE_SECURE)
                self.assertEqual(prod_http.SECURE_HSTS_SECONDS, 0)
        finally:
            sys.modules.pop('music_platform.settings.prod', None)

    def test_build_kafka_client_config_supports_plaintext_and_sasl(self):
        from django.test import override_settings
        from music_platform.realtime_bus import build_kafka_client_config

        with override_settings(
            KAFKA_BOOTSTRAP_SERVERS='192.168.1.40:9092',
            KAFKA_SECURITY_PROTOCOL='',
            KAFKA_SASL_USERNAME='',
            KAFKA_SASL_PASSWORD='',
            KAFKA_SSL_CA_LOCATION='',
        ):
            plain_conf = build_kafka_client_config()
            self.assertEqual(plain_conf['bootstrap.servers'], '192.168.1.40:9092')
            self.assertNotIn('security.protocol', plain_conf)

        with override_settings(
            KAFKA_BOOTSTRAP_SERVERS='192.168.1.40:9092',
            KAFKA_SECURITY_PROTOCOL='',
            KAFKA_SASL_MECHANISM='PLAIN',
            KAFKA_SASL_USERNAME='playmood_kafka',
            KAFKA_SASL_PASSWORD='secret',
            KAFKA_SSL_CA_LOCATION='/etc/ssl/ca.pem',
        ):
            sasl_conf = build_kafka_client_config()
            self.assertEqual(sasl_conf['security.protocol'], 'SASL_PLAINTEXT')
            self.assertEqual(sasl_conf['sasl.mechanism'], 'PLAIN')
            self.assertEqual(sasl_conf['sasl.username'], 'playmood_kafka')
            self.assertEqual(sasl_conf['sasl.password'], 'secret')
            self.assertEqual(sasl_conf['ssl.ca.location'], '/etc/ssl/ca.pem')

    def test_f1_no_channels_dependency_and_csp_header_present(self):
        from pathlib import Path
        from django.conf import settings

        web_root = Path(settings.BASE_DIR)
        for py_file in web_root.rglob('*.py'):
            rel = py_file.relative_to(web_root).as_posix()
            if rel.startswith(('staticfiles/', '.venv/', 'venv/')) or rel == 'accounts/tests.py':
                continue
            text = py_file.read_text(encoding='utf-8')
            self.assertNotIn('import channels', text, msg=f'Found channels import in {rel}')
            self.assertNotIn('from channels', text, msg=f'Found channels import in {rel}')

        res = self.client.get('/health/?type=liveness')
        self.assertEqual(res.status_code, 200)
        csp = res.get('Content-Security-Policy', '')
        self.assertIn("default-src 'self'", csp)
        self.assertIn("object-src 'none'", csp)