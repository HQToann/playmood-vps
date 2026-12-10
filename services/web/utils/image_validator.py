# utils/image_validator.py - Kiểm tra dung lượng, Content-Type và xác thực nội dung ảnh thật bằng Pillow
from PIL import Image

from accounts.exceptions import ValidationError

DEFAULT_MAX_IMAGE_SIZE = 5 * 1024 * 1024  # 5 MB
ALLOWED_IMAGE_CONTENT_TYPES = {
    'image/jpeg',
    'image/jpg',
    'image/png',
    'image/webp',
    'image/gif',
}
PILLOW_FORMAT_TO_EXT = {
    'JPEG': 'jpg',
    'PNG': 'png',
    'WEBP': 'webp',
    'GIF': 'gif',
}


def validate_uploaded_image(
    file_obj,
    *,
    field_name: str = 'image',
    max_size: int = DEFAULT_MAX_IMAGE_SIZE,
    allowed_content_types: set[str] | None = None,
    allowed_formats: set[str] | None = None,
) -> str:
    """
    Kiểm tra Content-Type, giới hạn kích thước và giải mã verify bằng Pillow.

    Trả về phần mở rộng an toàn ('jpg', 'png', 'webp', 'gif') dựa trên định dạng thật của Pillow.
    Ném ValidationError nếu file không hợp lệ, quá kích thước hoặc giả mạo header.
    """
    allowed_types = allowed_content_types or ALLOWED_IMAGE_CONTENT_TYPES
    valid_formats = allowed_formats or set(PILLOW_FORMAT_TO_EXT.keys())

    if file_obj is None:
        raise ValidationError('Thiếu file ảnh', fields={field_name: ['Thiếu file ảnh']})

    content_type = getattr(file_obj, 'content_type', '') or ''
    if content_type not in allowed_types:
        raise ValidationError(
            'Định dạng ảnh không hợp lệ',
            fields={field_name: ['Chỉ chấp nhận ảnh JPEG, PNG, WEBP hoặc GIF hợp lệ']},
        )

    file_size = getattr(file_obj, 'size', None)
    if file_size is None or file_size <= 0:
        raise ValidationError('File ảnh rỗng', fields={field_name: ['File ảnh không hợp lệ']})
    if file_size > max_size:
        max_mb = max_size // (1024 * 1024)
        raise ValidationError(
            f'File ảnh vượt quá {max_mb} MB',
            fields={field_name: [f'File tối đa {max_mb} MB']},
        )

    pos = file_obj.tell() if hasattr(file_obj, 'tell') else 0
    try:
        with Image.open(file_obj) as img:
            img_format = (img.format or '').upper()
            img.verify()
    except Exception as exc:
        raise ValidationError(
            'File ảnh không hợp lệ hoặc bị hỏng',
            fields={field_name: ['Không thể xác thực dữ liệu ảnh']},
        ) from exc
    finally:
        if hasattr(file_obj, 'seek'):
            try:
                file_obj.seek(pos)
            except Exception:
                pass

    if img_format not in valid_formats or img_format not in PILLOW_FORMAT_TO_EXT:
        raise ValidationError(
            'Định dạng ảnh không được hỗ trợ',
            fields={field_name: ['Định dạng ảnh thực tế không được hỗ trợ']},
        )

    return PILLOW_FORMAT_TO_EXT[img_format]
