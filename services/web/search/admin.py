# search/admin.py - File admin cho app search (không đăng ký model riêng, chỉ truy vấn qua selectors)
from django.contrib import admin

# App search không cần đăng ký model riêng vì chỉ thực hiện truy vấn lại
# các models đã có sẵn như Song, ArtistProfile, Playlist thông qua các selectors.
