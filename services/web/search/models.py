# search/models.py - File models cho app search (không khai báo bảng riêng, tái sử dụng models từ các app khác)
from django.db import models

# App search không cần khai báo models riêng vì nó chỉ thực hiện truy vấn (query) 
# lại các models đã có sẵn như Song, ArtistProfile, Playlist thông qua các selectors.
