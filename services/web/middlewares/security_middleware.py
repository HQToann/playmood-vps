# middlewares/security_middleware.py - Gắn header Content-Security-Policy (CSP) cho phản hồi HTTP để giảm thiểu rủi ro XSS
from django.conf import settings


class ContentSecurityPolicyMiddleware:
    """Gắn header Content-Security-Policy từ settings.CSP_POLICY nếu response chưa thiết lập."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        policy = getattr(settings, 'CSP_POLICY', None)
        if policy and 'Content-Security-Policy' not in response:
            response['Content-Security-Policy'] = policy
        return response
