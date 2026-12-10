# chat/validators.py - Kiểm tra nội dung tin nhắn, ảnh và đối tượng được chia sẻ trong chat
from urllib.parse import urlparse

from accounts.exceptions import ValidationError
from music.models import Song, Album
from playlists.models import Playlist
from posts.models import Post

MAX_MESSAGE_LENGTH = 2000
MAX_IMAGE_URL_LENGTH = 500
ALLOWED_CHAT_IMAGE_HOSTS = {'res.cloudinary.com'}


def validate_chat_image_url(image_url: str | None) -> None:
    """Chỉ cho phép URL ảnh HTTPS hợp lệ trỏ tới host Cloudinary."""
    if not image_url:
        return
    if not isinstance(image_url, str) or len(image_url.strip()) > MAX_IMAGE_URL_LENGTH:
        raise ValidationError(
            'URL ảnh không hợp lệ',
            fields={'image_url': ['URL ảnh không hợp lệ hoặc quá dài']},
        )
    parsed = urlparse(image_url.strip())
    if (
        parsed.scheme != 'https'
        or not parsed.hostname
        or parsed.hostname.lower() not in ALLOWED_CHAT_IMAGE_HOSTS
        or parsed.port is not None
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path
        or parsed.path == '/'
    ):
        raise ValidationError(
            'URL ảnh không hợp lệ',
            fields={'image_url': ['Chỉ chấp nhận URL ảnh HTTPS từ Cloudinary']},
        )


def validate_message_content(content: str, image_url: str, shared_song_id: str = None, shared_album_id: str = None, shared_playlist_id: str = None, shared_post_id: str = None):
    """
    Kiểm tra tính hợp lệ của tin nhắn:
    Phải có ít nhất 1 trong thứ: text, hình ảnh, bài hát, album, playlist, post.
    """
    if content is not None and not isinstance(content, str):
        raise ValidationError(
            'Tin nhắn không hợp lệ',
            fields={'content': ['Nội dung tin nhắn phải là chuỗi ký tự']},
        )
    if content and len(content.strip()) > MAX_MESSAGE_LENGTH:
        raise ValidationError(
            'Tin nhắn quá dài',
            fields={'content': [f'Nội dung tin nhắn không được vượt quá {MAX_MESSAGE_LENGTH} ký tự']},
        )

    validate_chat_image_url(image_url)

    if not (content or '').strip() and not image_url and not shared_song_id and not shared_album_id and not shared_playlist_id and not shared_post_id:
        raise ValidationError(
            'Tin nhắn không hợp lệ', 
            fields={'content': ['Tin nhắn phải có nội dung chữ, ảnh hoặc đính kèm']}
        )
    
    if shared_song_id:
        if not Song.objects.filter(id=shared_song_id).exists():
            raise ValidationError(
                'Bài hát không hợp lệ',
                fields={'shared_song_id': ['Bài hát đính kèm không tồn tại hoặc đã bị xoá']}
            )
            
    if shared_album_id:
        if not Album.objects.filter(id=shared_album_id).exists():
            raise ValidationError(
                'Album không hợp lệ',
                fields={'shared_album_id': ['Album đính kèm không tồn tại hoặc đã bị xoá']}
            )
            
    if shared_playlist_id:
        if not Playlist.objects.filter(id=shared_playlist_id).exists():
            raise ValidationError(
                'Playlist không hợp lệ',
                fields={'shared_playlist_id': ['Playlist đính kèm không tồn tại hoặc đã bị xoá']}
            )
            
    if shared_post_id:
        if not Post.objects.filter(id=shared_post_id).exists():
            raise ValidationError(
                'Bài viết không hợp lệ',
                fields={'shared_post_id': ['Bài viết đính kèm không tồn tại hoặc đã bị xoá']}
            )