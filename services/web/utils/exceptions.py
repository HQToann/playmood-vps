# utils/exceptions.py - Tập trung các ngoại lệ nghiệp vụ và hàm handle_exception() dùng chung cho toàn bộ views
import logging

from django.http import JsonResponse
from django_ratelimit.exceptions import Ratelimited

from accounts.exceptions import (
    AppException,
    ValidationError,
    AuthenticationError,
    PermissionDenied,
    AccountInactive,
    NotFound,
    AlreadyExists,
    BlockedError,
    ArtistOnlyError,
    AdminOnlyError,
)
from utils.ratelimit_helpers import rate_limited_response

logger = logging.getLogger(__name__)

APP_EXCEPTION_STATUS_MAP = {
    'VALIDATION_ERROR': 400,
    'GENRE_HAS_SONGS': 400,
    'ALREADY_PUBLISHED': 400,
    'INVALID_PARENT': 400,
    'AUTH_REQUIRED': 401,
    'PERMISSION_DENIED': 403,
    'PREMISSION_DENIED': 403,
    'ACCOUNT_INACTIVE': 403,
    'BLOCKED': 403,
    'ARTIST_ONLY': 403,
    'ADMIN_ONLY': 403,
    'DOWNLOAD_NOT_ALLOWED': 403,
    'ADMIN_LOCKED': 403,
    'NOT_FRIENDS': 403,
    'NOT_FOUND': 404,
    'POST_NOT_FOUND': 404,
    'COMMENT_NOT_FOUND': 404,
    'ALREADY_EXISTS': 409,
}


def handle_exception(e: Exception, log: logging.Logger | None = None) -> JsonResponse:
    """Map ngoại lệ nghiệp vụ hoặc lỗi hệ thống sang JsonResponse chuẩn (không lộ str(e) ở lỗi 500)."""
    if isinstance(e, Ratelimited):
        return rate_limited_response()

    if isinstance(e, AppException):
        error_code = getattr(e, 'error_code', None) or getattr(e, 'default_code', 'API_ERROR')
        message = getattr(e, 'message', None) or getattr(e, 'default_detail', None) or str(e)
        explicit_status = getattr(e, 'status_code', None)
        status_code = explicit_status if isinstance(explicit_status, int) else APP_EXCEPTION_STATUS_MAP.get(error_code, 400)

        payload = {
            'code': error_code,
            'message': message,
        }
        if isinstance(e, ValidationError) or getattr(e, 'fields', None):
            payload['fields'] = getattr(e, 'fields', {})

        return JsonResponse({'success': False, 'error': payload}, status=status_code)

    active_logger = log or logger
    active_logger.exception('Unhandled exception: %s', e)
    return JsonResponse(
        {
            'success': False,
            'error': {
                'code': 'SERVER_ERROR',
                'message': 'Đã xảy ra lỗi máy chủ nội bộ. Vui lòng thử lại sau.',
            },
        },
        status=500,
    )


__all__ = [
    'AppException',
    'ValidationError',
    'AuthenticationError',
    'PermissionDenied',
    'AccountInactive',
    'NotFound',
    'AlreadyExists',
    'BlockedError',
    'ArtistOnlyError',
    'AdminOnlyError',
    'APP_EXCEPTION_STATUS_MAP',
    'handle_exception',
]
