# middlewares/error_middleware.py - Bắt AppException và lỗi 500 trên các route /api/ để trả về JSON đồng nhất
import logging
from django_ratelimit.exceptions import Ratelimited
from accounts.exceptions import AppException
from utils.exceptions import handle_exception
from utils.ratelimit_helpers import rate_limited_response

logger = logging.getLogger(__name__)

class GlobalErrorMiddleware:
    """Bắt các ngoại lệ ở tầng View và trả về JSON đồng nhất cho API."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        if isinstance(exception, Ratelimited):
            logger.warning("Vượt quá rate limit tại %s", request.path)
            return rate_limited_response()

        # Chỉ xử lý các route API
        if not request.path.startswith('/api/'):
            return None

        if isinstance(exception, AppException):
            logger.warning(
                "API AppException [%s] tại %s: %s",
                getattr(exception, 'error_code', 'API_ERROR'),
                request.path,
                getattr(exception, 'message', str(exception)),
            )
            return handle_exception(exception, logger)

        # Lỗi server không lường trước: ghi stack trace và trả thông báo chuẩn
        logger.exception("Lỗi hệ thống chưa xử lý tại %s: %s", request.path, str(exception))
        return handle_exception(exception, logger)