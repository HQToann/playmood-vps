# utils/ratelimit_helpers.py - Helper trích xuất client IP sau proxy và wrapper @safe_ratelimit trả 429 JSON (fail-open khi Redis lỗi)

from functools import wraps
import ipaddress
import logging

from django.http import JsonResponse
from django_ratelimit.core import is_ratelimited

logger = logging.getLogger(__name__)


def _parse_valid_ip(raw_value: str | None) -> str | None:
    if not raw_value:
        return None
    candidate = raw_value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(request) -> str:
    """
    Lấy IP thực của client ưu tiên qua header Cloudflare / reverse proxy
    (CF-Connecting-IP -> X-Forwarded-For đầu tiên -> REMOTE_ADDR).
    """
    cf_ip = _parse_valid_ip(request.META.get('HTTP_CF_CONNECTING_IP'))
    if cf_ip:
        return cf_ip

    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        first_hop = xff.split(',', 1)[0]
        xff_ip = _parse_valid_ip(first_hop)
        if xff_ip:
            return xff_ip

    remote_ip = _parse_valid_ip(request.META.get('REMOTE_ADDR'))
    return remote_ip or '127.0.0.1'


def rate_limited_response() -> JsonResponse:
    """Payload JSON 429 chuẩn khi vượt giới hạn tần suất."""
    return JsonResponse(
        {
            'success': False,
            'error': {
                'code': 'RATE_LIMITED',
                'message': 'Quá nhiều yêu cầu, vui lòng thử lại sau.',
            },
        },
        status=429,
    )


def safe_ratelimit(*, group: str | None = None, key: str = 'ip', rate: str = '10/m', method: str = 'POST', block: bool = True):
    """
    Decorator dựa trên django_ratelimit.core.is_ratelimited:
    - Trả HTTP 429 JSON nhất quán khi bị chặn.
    - Fail-open chỉ khi kiểm tra cache rate-limit lỗi (không bao giờ nuốt exception từ view).
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            old_limited = getattr(request, 'limited', False)
            limited = False
            try:
                limited = is_ratelimited(
                    request=request,
                    group=group,
                    fn=view_func,
                    key=key,
                    rate=rate,
                    method=method,
                    increment=True,
                )
            except Exception as exc:
                logger.warning('Ratelimit cache error (%s), failing open for %s', exc, request.path)
                limited = False

            request.limited = limited or old_limited
            if limited and block:
                logger.warning('Rate limit exceeded: group=%s path=%s ip=%s', group, request.path, get_client_ip(request))
                return rate_limited_response()

            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
