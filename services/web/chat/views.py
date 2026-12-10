# chat/views.py - Tầng HTTP xử lý API cuộc trò chuyện, tin nhắn và upload ảnh chat
import json
from django.views import View
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect

# Import các file nghiệp vụ
from music_platform.realtime_bus import publish_room_on_commit
from utils.exceptions import handle_exception
from utils.image_validator import validate_uploaded_image
from . import selectors
from . import services

@method_decorator(csrf_protect, name='dispatch')
class ConversationListView(View):
    """
    GET /api/v1/chat/conversations/
    Lấy danh sách các cuộc trò chuyện của user hiện tại.
    """
    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'Vui lòng đăng nhập'}}, status=401)
            
        try:
            # Gọi hàm ở selectors.py
            conversations = selectors.list_user_conversations(request.user)
            return JsonResponse({'success': True, 'data': conversations})
        except Exception as e:
            return handle_exception(e)
            
    """
    POST /api/v1/chat/conversations/
    Tạo hoặc mở một cuộc trò chuyện 1-1 với bạn bè.
    Body: { "target_user_id": "<uuid>" }
    """
    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'Vui lòng đăng nhập'}}, status=401)
            
        try:
            body = json.loads(request.body)
            target_user_id = body.get('target_user_id')
            
            if not target_user_id:
                return JsonResponse({'success': False, 'error': {'code': 'VALIDATION_ERROR', 'message': 'Thiếu target_user_id'}}, status=400)
                
            from accounts.models import User
            target_user = User.objects.get(id=target_user_id)
            
            # Gọi hàm ở services.py
            conv, created = services.get_or_create_direct_conversation(request.user, target_user)
            
            return JsonResponse({
                'success': True, 
                'data': conv.to_dict(viewer=request.user),
                'is_new': created
            }, status=201 if created else 200)
            
        except User.DoesNotExist:
            return JsonResponse({'success': False, 'error': {'code': 'NOT_FOUND', 'message': 'Không tìm thấy người dùng'}}, status=404)
        except Exception as e:
            return handle_exception(e)


@method_decorator(csrf_protect, name='dispatch')
class MessageListView(View):
    """
    GET /api/v1/chat/conversations/<conversation_id>/messages/
    Lấy lịch sử tin nhắn của một cuộc trò chuyện (có phân trang).
    """
    def get(self, request, conversation_id):
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'Vui lòng đăng nhập'}}, status=401)
            
        try:
            page = int(request.GET.get('page', 1))
            page_size = int(request.GET.get('page_size', 20))
            
            # Gọi hàm ở selectors.py
            result = selectors.list_messages_in_conversation(
                conversation_id=conversation_id,
                user=request.user,
                page=page,
                page_size=page_size
            )
            return JsonResponse({'success': True, 'data': result})
            
        except ValueError:
            return JsonResponse({'success': False, 'error': {'code': 'VALIDATION_ERROR', 'message': 'Tham số phân trang không hợp lệ'}}, status=400)
        except Exception as e:
            return handle_exception(e)
            
    def post(self, request, conversation_id):
        """
        POST /api/v1/chat/conversations/<conversation_id>/messages/
        Gửi tin nhắn thông qua API (Dùng cho tính năng chia sẻ)
        """
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'Vui lòng đăng nhập'}}, status=401)
            
        try:
            body = json.loads(request.body)
            # Gọi services để tạo tin nhắn
            msg = services.create_message(request.user, conversation_id, body)
            msg_data = msg.to_dict()

            # Bắn qua Redis Pub/Sub để Pod realtime đẩy tới các thành viên trong room
            publish_room_on_commit(
                f'chat_{conversation_id}',
                {
                    'type': 'new_message',
                    'data': msg_data,
                },
            )

            return JsonResponse({'success': True, 'data': msg_data}, status=201)
        except Exception as e:
            return handle_exception(e)

@method_decorator(csrf_protect, name='dispatch')
class UploadImageView(View):
    """
    POST /api/v1/chat/upload-image/
    Upload ảnh lên server/cloudinary và trả về URL để gửi qua WebSockets.
    """
    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({'success': False, 'error': {'code': 'AUTH_REQUIRED', 'message': 'Vui lòng đăng nhập'}}, status=401)
            
        try:
            image_file = request.FILES.get('image')
            if not image_file:
                return JsonResponse({'success': False, 'error': {'code': 'VALIDATION_ERROR', 'message': 'Không có file ảnh'}}, status=400)

            # Kiểm tra giới hạn kích thước (5MB), Content-Type và nội dung ảnh thật bằng Pillow
            ext = validate_uploaded_image(image_file, field_name='image')

            # Upload dùng default_storage (sẽ tự động đẩy lên Cloudinary theo settings)
            from django.core.files.storage import default_storage
            import uuid

            filename = f"chat_images/{uuid.uuid4()}.{ext}"
            path = default_storage.save(filename, image_file)
            url = default_storage.url(path)
            
            # Đảm bảo dùng HTTPS cho Cloudinary URL nếu có thể (nhưng default_storage thường tự lo)
            return JsonResponse({
                'success': True, 
                'data': {
                    'image_url': url
                }
            })
            
        except Exception as e:
            return handle_exception(e)
