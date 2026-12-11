// static/js/chat.js - Logic kết nối WebSocket chat, tải cuộc trò chuyện, gửi/nhận tin nhắn và ảnh
(function () {
if (window.__pmChatInitialized) return;
window.__pmChatInitialized = true;

var chatSocket = null;
var currentConversationId = null;
var currentTargetUserId = null;
var typingTimeout = null;
var isTyping = false;

// Variables for grouping messages
var lastMessageSenderId = null;
var lastMessageTimestamp = null;
var renderedMessageIds = new Set();

var DEFAULT_CHAT_MEDIA_COVER = 'https://images.unsplash.com/photo-1614680376593-902f74a7460c?ixlib=rb-4.0.3&auto=format&fit=crop&w=300&q=80';
var DEFAULT_CHAT_AVATAR = 'https://ui-avatars.com/api/?name=User';

function getSafeMediaUrl(rawUrl, fallback = '', allowDataImage = false) {
    if (typeof rawUrl !== 'string') return fallback;
    const trimmed = rawUrl.trim();
    if (!trimmed) return fallback;

    if (allowDataImage && /^data:image\/(png|jpeg|jpg|gif|webp);base64,/i.test(trimmed)) {
        return trimmed;
    }
    if (trimmed.startsWith('/') && !trimmed.startsWith('//')) {
        return trimmed;
    }

    try {
        const parsed = new URL(trimmed, window.location.origin);
        if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
            return parsed.href;
        }
    } catch (_) {
        return fallback;
    }
    return fallback;
}

function createSharedMediaCard({ href, cover, title, iconClass, subtitle, onClick }) {
    const link = document.createElement('a');
    link.href = href;
    link.className = 'msg-song-card text-decoration-none';
    if (onClick) {
        link.addEventListener('click', (e) => {
            e.preventDefault();
            onClick();
        });
    } else {
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
    }

    const img = document.createElement('img');
    img.src = getSafeMediaUrl(cover, DEFAULT_CHAT_MEDIA_COVER);
    img.className = 'msg-song-cover shadow-sm';
    link.appendChild(img);

    const info = document.createElement('div');
    info.className = 'overflow-hidden';

    const titleEl = document.createElement('div');
    titleEl.className = 'text-truncate fw-bold text-white';
    titleEl.style.fontSize = '0.85rem';
    titleEl.textContent = title || '';

    const subEl = document.createElement('div');
    subEl.className = 'text-truncate text-white-50';
    subEl.style.fontSize = '0.75rem';
    const icon = document.createElement('i');
    icon.className = iconClass;
    subEl.appendChild(icon);
    subEl.appendChild(document.createTextNode(` ${subtitle}`));

    info.appendChild(titleEl);
    info.appendChild(subEl);
    link.appendChild(info);
    return link;
}

// DOM Elements
var chatWidget = document.getElementById('chatWidget');
var closeChatBtn = document.getElementById('closeChatBtn');
var chatHeaderName = document.getElementById('chatHeaderName');
var chatHeaderAvatar = document.getElementById('chatHeaderAvatar');
var chatHeaderStatus = document.getElementById('chatHeaderStatus');
var chatHeaderOnlineDot = document.getElementById('chatHeaderOnlineDot');
var chatHeaderProfileLink = document.getElementById('chatHeaderProfileLink');

var chatMessages = document.getElementById('chatMessages');
var chatBody = document.getElementById('chatBody');
var chatLoading = document.getElementById('chatLoading');
var chatTypingIndicator = document.getElementById('chatTypingIndicator');

var chatForm = document.getElementById('chatForm');
var chatInput = document.getElementById('chatInput');
var chatSendBtn = document.getElementById('chatSendBtn');

// Đóng chat
if (closeChatBtn) {
    closeChatBtn.addEventListener('click', () => {
        closeChat();
    });
}

function closeChat() {
    chatWidget.classList.add('d-none');
    if (chatSocket) {
        chatSocket.close();
        chatSocket = null;
    }
    currentConversationId = null;
    currentTargetUserId = null;
    lastMessageSenderId = null;
    lastMessageTimestamp = null;
    renderedMessageIds.clear();
}

// Cập nhật giao diện online header popup chat
function updateChatHeaderOnlineState(isOnline) {
    if (!chatHeaderStatus || !chatHeaderOnlineDot) return;
    if (isOnline) {
        chatHeaderStatus.innerText = "Đang hoạt động";
        chatHeaderOnlineDot.classList.remove('offline');
    } else {
        chatHeaderStatus.innerText = "Không hoạt động";
        chatHeaderOnlineDot.classList.add('offline');
    }
}

if (window.__pmChatPresenceHandler) {
    window.removeEventListener('playmood:presence_update', window.__pmChatPresenceHandler);
}
window.__pmChatPresenceHandler = function(e) {
    if (!currentTargetUserId || (chatWidget && chatWidget.classList.contains('d-none'))) return;
    if (String(e.detail?.user_id) === String(currentTargetUserId)) {
        updateChatHeaderOnlineState(e.detail?.status === 'online');
    }
};
window.addEventListener('playmood:presence_update', window.__pmChatPresenceHandler);

if (window.__pmChatPresenceSnapshotHandler) {
    window.removeEventListener('playmood:presence_snapshot', window.__pmChatPresenceSnapshotHandler);
}
window.__pmChatPresenceSnapshotHandler = function() {
    if (!currentTargetUserId || (chatWidget && chatWidget.classList.contains('d-none'))) return;
    if (window.__pmOnlineUserIds instanceof Set) {
        updateChatHeaderOnlineState(window.__pmOnlineUserIds.has(String(currentTargetUserId)));
    }
};
window.addEventListener('playmood:presence_snapshot', window.__pmChatPresenceSnapshotHandler);

// Mở chat từ màn hình bạn bè
window.openChat = async function(friendId, friendName, friendAvatar, isOnline = false) {
    if (!window.CURRENT_USER_AUTHENTICATED) {
        alert("Vui lòng đăng nhập để nhắn tin!");
        return;
    }

    // Nếu đang mở khung chat của người này thì thôi
    if (currentTargetUserId === friendId && !chatWidget.classList.contains('d-none')) {
        return;
    }

    // Đóng socket cũ nếu có
    if (chatSocket) {
        chatSocket.close();
    }

    currentTargetUserId = friendId;
    
    // Cập nhật giao diện ban đầu
    chatHeaderName.innerText = friendName;
    chatHeaderAvatar.src = friendAvatar;
    chatHeaderProfileLink.href = `/profile/${friendId}/`;
    
    const effectiveOnline = (window.__pmPresenceReady && window.__pmOnlineUserIds instanceof Set)
        ? window.__pmOnlineUserIds.has(String(friendId))
        : Boolean(isOnline);
    updateChatHeaderOnlineState(effectiveOnline);

    // Hiển thị khung chat (Loading)
    chatWidget.classList.remove('d-none');
    chatMessages.innerHTML = '';
    renderedMessageIds.clear();
    chatLoading.classList.remove('d-none');
    chatInput.value = '';
    updateSendButtonState();

    try {
        // Lấy hoặc tạo mới Conversation (API POST)
        const csrfToken = getCookie('csrftoken'); // Dùng hàm getCookie từ main.js
        const response = await fetch('/api/v1/chat/conversations/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': csrfToken
            },
            body: JSON.stringify({ target_user_id: friendId })
        });
        
        const data = await response.json();
        
        if (data.success) {
            currentConversationId = data.data.id;
            // Tải tin nhắn cũ
            await loadMessageHistory(currentConversationId);
            // Kết nối WebSocket
            connectWebSocket(currentConversationId);
        } else {
            alert(data.error?.message || "Không thể mở cuộc trò chuyện.");
            closeChat();
        }
    } catch (error) {
        console.error("Chat API Error:", error);
        alert("Lỗi kết nối tới máy chủ Chat.");
        closeChat();
    } finally {
        chatLoading.classList.add('d-none');
    }
};

// Tải lịch sử tin nhắn
async function loadMessageHistory(conversationId) {
    try {
        const response = await fetch(`/api/v1/chat/conversations/${conversationId}/messages/?page=1&page_size=50`);
        const data = await response.json();
        
        if (data.success && data.data.items) {
            chatMessages.innerHTML = '';
            renderedMessageIds.clear();
            lastMessageSenderId = null;
            lastMessageTimestamp = null;
            
            // Xóa .reverse() vì BE đã trả về tin nhắn cũ ở đầu, tin mới ở cuối (tăng dần theo thời gian)
            const items = data.data.items; 
            items.forEach(msg => {
                appendMessageToUI(msg);
            });
            scrollToBottom();
        }
    } catch (error) {
        console.error("Lỗi tải lịch sử tin nhắn", error);
    }
}

// Kết nối WebSocket
function connectWebSocket(conversationId) {
    if (chatSocket) {
        chatSocket.close();
    }

    const protocol = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
    const wsUrl = `${protocol}${window.location.host}/ws/chat/conversation/${conversationId}/`;

    const handlers = {
        onopen() {
            console.log("Đã kết nối WebSocket Chat");
            // Gửi event đã xem khi vừa kết nối vào room
            if (chatSocket && chatSocket.readyState === WebSocket.OPEN) {
                chatSocket.send(JSON.stringify({
                    'type': 'mark_read'
                }));
            }
        },
        onmessage(e) {
            const data = JSON.parse(e.data);
            const eventType = data.type;

            if (eventType === 'new_message') {
                const msg = data.data;
                appendMessageToUI(msg);
                scrollToBottom();

                // Ẩn chữ đang gõ nếu có tin nhắn gửi tới
                if (msg.sender && msg.sender.id !== window.CURRENT_USER_ID) {
                    hideTypingIndicator();
                    // Đánh dấu đã đọc nếu đang mở chat
                    if (document.visibilityState === 'visible' && chatSocket && chatSocket.readyState === WebSocket.OPEN) {
                        chatSocket.send(JSON.stringify({ 'type': 'mark_read' }));
                    }
                }
            } else if (eventType === 'typing_status') {
                if (data.user_id !== window.CURRENT_USER_ID) {
                    if (data.is_typing) {
                        showTypingIndicator();
                    } else {
                        hideTypingIndicator();
                    }
                }
            } else if (eventType === 'read_receipt') {
                // Có thể xử lý hiện chữ "Đã xem" dưới tin nhắn cuối cùng
            } else if (eventType === 'error' && data.message) {
                alert(data.message);
            }
        },
        onclose() {
            console.log("WebSocket Chat bị đóng");
        },
    };

    if (typeof window.pmCreateManagedWebSocket === 'function') {
        chatSocket = window.pmCreateManagedWebSocket(wsUrl, handlers);
    } else {
        chatSocket = new WebSocket(wsUrl);
        chatSocket.onopen = handlers.onopen;
        chatSocket.onmessage = handlers.onmessage;
        chatSocket.onclose = handlers.onclose;
    }
}

// Render bong bóng tin nhắn
function appendMessageToUI(msg) {
    if (!msg) return;
    if (msg.id) {
        const msgId = String(msg.id);
        if (renderedMessageIds.has(msgId)) {
            return;
        }
    }

    const isMe = msg.sender && msg.sender.id === window.CURRENT_USER_ID;
    const msgTime = new Date(msg.created_at);
    
    // 1. Phân tích khoảng cách thời gian (Time Divider)
    let showTimeDivider = false;
    if (!lastMessageTimestamp) {
        showTimeDivider = true;
    } else {
        const diffMinutes = (msgTime - lastMessageTimestamp) / (1000 * 60);
        if (diffMinutes > 30) { // Nếu cách nhau hơn 30 phút thì hiện mốc thời gian
            showTimeDivider = true;
        }
    }
    
    if (showTimeDivider) {
        const timeDiv = document.createElement('div');
        timeDiv.className = 'text-center text-muted-custom my-3';
        timeDiv.style.fontSize = '0.75rem';
        const formattedTime = msgTime.toLocaleTimeString('vi-VN', {hour: '2-digit', minute:'2-digit'}) + ' ' + msgTime.toLocaleDateString('vi-VN', {day: 'numeric', month: 'long', year: 'numeric'});
        timeDiv.innerText = formattedTime;
        chatMessages.appendChild(timeDiv);
    }
    
    // 2. Ẩn avatar của tin nhắn cũ cùng cụm (để avatar luôn ở tin cuối cùng như Messenger)
    if (!isMe && lastMessageSenderId === msg.sender?.id && !showTimeDivider) {
        const previousThem = chatMessages.querySelectorAll('.msg-wrapper.them');
        if (previousThem.length > 0) {
            const lastThem = previousThem[previousThem.length - 1];
            const oldAvatar = lastThem.querySelector('.msg-avatar-img');
            if (oldAvatar) {
                oldAvatar.style.visibility = 'hidden'; // Giấu đi nhưng vẫn chiếm diện tích
            }
        }
    }

    const wrapper = document.createElement('div');
    wrapper.className = `msg-wrapper ${isMe ? 'me' : 'them'}`;
    if (msg.id) {
        wrapper.dataset.msgId = String(msg.id);
    }
    
    // Cấu trúc flex ngang cho wrapper để đặt avatar
    wrapper.style.display = 'flex';
    wrapper.style.flexDirection = 'row';
    wrapper.style.alignItems = 'flex-end'; // Avatar sẽ nằm ở đáy bong bóng
    wrapper.style.gap = '8px';
    wrapper.style.marginBottom = '2px';
    
    // Nếu là tin nhắn mới khác người gửi, cách ra 1 tí
    if (lastMessageSenderId !== msg.sender?.id || showTimeDivider) {
        wrapper.style.marginTop = '10px';
    }
    
    const bubbleEl = document.createElement('div');
    bubbleEl.className = 'msg-bubble';
    let hasContent = false;

    if (msg.image_url) {
        const safeImgUrl = getSafeMediaUrl(msg.image_url, '');
        if (safeImgUrl) {
            const imgEl = document.createElement('img');
            imgEl.src = safeImgUrl;
            imgEl.className = 'msg-image';
            imgEl.addEventListener('click', () => window.open(safeImgUrl, '_blank', 'noopener,noreferrer'));
            bubbleEl.appendChild(imgEl);
            hasContent = true;
        }
    }
    if (msg.content) {
        const textDiv = document.createElement('div');
        textDiv.textContent = msg.content;
        bubbleEl.appendChild(textDiv);
        hasContent = true;
    }
    if (msg.shared_song) {
        const song = msg.shared_song;
        bubbleEl.appendChild(createSharedMediaCard({
            href: '#',
            cover: song.cover_image,
            title: song.title,
            iconClass: 'bi bi-music-note-beamed text-accent',
            subtitle: 'Bài hát',
            onClick: () => {
                if (typeof playSong === 'function') playSong(song.id);
            },
        }));
        hasContent = true;
    }
    if (msg.shared_album) {
        const album = msg.shared_album;
        bubbleEl.appendChild(createSharedMediaCard({
            href: `/album/${encodeURIComponent(album.id)}/`,
            cover: album.cover_image,
            title: album.title,
            iconClass: 'bi bi-disc text-accent',
            subtitle: 'Album',
        }));
        hasContent = true;
    }
    if (msg.shared_playlist) {
        const playlist = msg.shared_playlist;
        bubbleEl.appendChild(createSharedMediaCard({
            href: `/playlist/${encodeURIComponent(playlist.id)}/`,
            cover: playlist.cover_image,
            title: playlist.title,
            iconClass: 'bi bi-collection-play text-accent',
            subtitle: 'Playlist',
        }));
        hasContent = true;
    }
    if (msg.shared_post) {
        const post = msg.shared_post;
        const postLink = document.createElement('a');
        postLink.href = '/feed/';
        postLink.target = '_blank';
        postLink.rel = 'noopener noreferrer';
        postLink.className = 'msg-song-card text-decoration-none';
        postLink.style.padding = '10px';
        postLink.style.flexDirection = 'column';
        postLink.style.alignItems = 'flex-start';
        postLink.style.maxWidth = '200px';

        const headerDiv = document.createElement('div');
        headerDiv.className = 'overflow-hidden mb-2';

        const authorDiv = document.createElement('div');
        authorDiv.className = 'text-truncate fw-bold text-white';
        authorDiv.style.fontSize = '0.85rem';
        authorDiv.textContent = post.author || '';

        const labelDiv = document.createElement('div');
        labelDiv.className = 'text-truncate text-white-50';
        labelDiv.style.fontSize = '0.75rem';
        const postIcon = document.createElement('i');
        postIcon.className = 'bi bi-file-post text-accent';
        labelDiv.appendChild(postIcon);
        labelDiv.appendChild(document.createTextNode(' Bài viết'));

        headerDiv.appendChild(authorDiv);
        headerDiv.appendChild(labelDiv);

        const contentDiv = document.createElement('div');
        contentDiv.className = 'text-truncate text-white';
        contentDiv.style.fontSize = '0.85rem';
        contentDiv.style.maxWidth = '100%';
        contentDiv.style.whiteSpace = 'normal';
        contentDiv.style.display = '-webkit-box';
        contentDiv.style.webkitLineClamp = '3';
        contentDiv.style.webkitBoxOrient = 'vertical';
        contentDiv.style.overflow = 'hidden';
        contentDiv.textContent = post.content || '';

        postLink.appendChild(headerDiv);
        postLink.appendChild(contentDiv);
        bubbleEl.appendChild(postLink);
        hasContent = true;
    }
    if (!hasContent) return;

    if (!isMe) {
        const avatarImg = document.createElement('img');
        avatarImg.src = getSafeMediaUrl(msg.sender?.avatar, DEFAULT_CHAT_AVATAR);
        avatarImg.className = 'rounded-circle msg-avatar-img';
        avatarImg.style.width = '28px';
        avatarImg.style.height = '28px';
        avatarImg.style.objectFit = 'cover';
        avatarImg.style.flexShrink = '0';
        avatarImg.style.transition = 'visibility 0s';
        wrapper.appendChild(avatarImg);
    }

    // Gói bong bóng vào một div con để căn lề phải cho tin nhắn của mình
    const colDiv = document.createElement('div');
    colDiv.style.display = 'flex';
    colDiv.style.flexDirection = 'column';
    colDiv.style.maxWidth = isMe ? '100%' : 'calc(100% - 36px)';
    colDiv.style.alignItems = isMe ? 'flex-end' : 'flex-start';
    colDiv.appendChild(bubbleEl);
    wrapper.appendChild(colDiv);
    
    chatMessages.appendChild(wrapper);
    if (msg.id) {
        renderedMessageIds.add(String(msg.id));
    }
    
    lastMessageSenderId = msg.sender?.id;
    lastMessageTimestamp = msgTime;
}

// Khởi tạo các biến UI mới
var chatAttachmentPreview = document.getElementById('chatAttachmentPreview');
var chatAttachmentPreviewContent = document.getElementById('chatAttachmentPreviewContent');
var chatRemoveAttachmentBtn = document.getElementById('chatRemoveAttachmentBtn');
var pendingAttachment = null; // Có thể là {type: 'image', file: File, preview: string} hoặc {type: 'song', id: string, title: string, cover: string}

// Xử lý hiển thị Preview
function updateAttachmentPreview() {
    chatAttachmentPreviewContent.replaceChildren();
    if (!pendingAttachment) {
        chatAttachmentPreview.classList.add('d-none');
        chatAttachmentPreview.classList.remove('d-flex');
        updateSendButtonState();
        return;
    }

    chatAttachmentPreview.classList.remove('d-none');
    chatAttachmentPreview.classList.add('d-flex');

    const img = document.createElement('img');
    img.className = 'rounded';
    img.style.width = '40px';
    img.style.height = '40px';
    img.style.objectFit = 'cover';

    const label = document.createElement('span');
    label.className = 'text-truncate text-white';
    label.style.fontSize = '0.85rem';

    if (pendingAttachment.type === 'image') {
        img.src = getSafeMediaUrl(pendingAttachment.preview, DEFAULT_CHAT_MEDIA_COVER, true);
        label.textContent = 'Hình ảnh đính kèm';
    } else if (pendingAttachment.type === 'song') {
        img.src = getSafeMediaUrl(pendingAttachment.cover, DEFAULT_CHAT_MEDIA_COVER);
        label.textContent = pendingAttachment.title || '';
    }

    chatAttachmentPreviewContent.appendChild(img);
    chatAttachmentPreviewContent.appendChild(label);
    updateSendButtonState();
}

if (chatRemoveAttachmentBtn) {
    chatRemoveAttachmentBtn.addEventListener('click', function() {
        pendingAttachment = null;
        if(chatImageInput) chatImageInput.value = '';
        updateAttachmentPreview();
    });
}

// Xử lý Gửi tin nhắn (Cả text và attachment)
chatForm.addEventListener('submit', async function(e) {
    e.preventDefault();
    const text = chatInput.value.trim();
    
    if (!text && !pendingAttachment) return; // Không có gì để gửi
    if (!chatSocket || chatSocket.readyState !== WebSocket.OPEN) return;
    
    // Nếu có ảnh đính kèm, tải ảnh lên trước
    if (pendingAttachment && pendingAttachment.type === 'image') {
        const file = pendingAttachment.file;
        
        // Disable UI tạm thời
        const originalValue = chatInput.value;
        chatInput.value = 'Đang tải ảnh lên...';
        chatInput.disabled = true;
        chatSendBtn.disabled = true;
        
        try {
            const formData = new FormData();
            formData.append('image', file);
            
            const csrfToken = getCookie('csrftoken');
            const response = await fetch('/api/v1/chat/upload-image/', {
                method: 'POST',
                headers: { 'X-CSRFToken': csrfToken },
                body: formData
            });
            
            const data = await response.json();
            
            if (data.success && data.data.image_url) {
                // Gửi tin nhắn có chứa ảnh
                chatSocket.send(JSON.stringify({
                    'type': 'send_message',
                    'content': text,
                    'image_url': data.data.image_url
                }));
            } else {
                alert(data.error?.message || 'Lỗi tải ảnh');
                return; // Dừng lại nếu lỗi
            }
        } catch (e) {
            console.error(e);
            alert('Lỗi kết nối khi tải ảnh');
            return;
        } finally {
            chatInput.value = originalValue;
            chatInput.disabled = false;
        }
    } 
    // Nếu đính kèm là nhạc
    else if (pendingAttachment && pendingAttachment.type === 'song') {
        chatSocket.send(JSON.stringify({
            'type': 'send_message',
            'content': text,
            'shared_song_id': pendingAttachment.id
        }));
    }
    // Gửi tin nhắn text thuần tuý
    else {
        chatSocket.send(JSON.stringify({
            'type': 'send_message',
            'content': text
        }));
    }
    
    // Reset UI sau khi gửi
    chatInput.value = '';
    pendingAttachment = null;
    if(chatImageInput) chatImageInput.value = '';
    updateAttachmentPreview();
    
    // Reset typing status
    isTyping = false;
    chatSocket.send(JSON.stringify({ 'type': 'typing_status', 'is_typing': false }));
});

// Xử lý Chọn ảnh (Chỉ lưu vào Preview, không gửi ngay)
var chatImageInput = document.getElementById('chatImageInput');
if (chatImageInput) {
    chatImageInput.addEventListener('change', function() {
        const file = this.files[0];
        if (!file) return;
        
        if (!file.type.startsWith('image/')) {
            alert('Vui lòng chọn file ảnh hợp lệ');
            this.value = '';
            return;
        }
        if (file.size > 5 * 1024 * 1024) {
            alert('Kích thước ảnh không được vượt quá 5MB');
            this.value = '';
            return;
        }
        
        // Đọc file để hiển thị preview
        const reader = new FileReader();
        reader.onload = function(e) {
            pendingAttachment = {
                type: 'image',
                file: file,
                preview: e.target.result
            };
            updateAttachmentPreview();
        };
        reader.readAsDataURL(file);
    });
}

// Auto Resize Input & Bắt sự kiện gõ phím
chatInput.addEventListener('input', function() {
    this.style.height = 'auto';
    this.style.height = (this.scrollHeight < 120 ? this.scrollHeight : 120) + 'px';
    updateSendButtonState();
    
    // Báo trạng thái đang gõ
    if (!isTyping && chatSocket && chatSocket.readyState === WebSocket.OPEN) {
        isTyping = true;
        chatSocket.send(JSON.stringify({ 'type': 'typing_status', 'is_typing': true }));
    }
    
    clearTimeout(typingTimeout);
    typingTimeout = setTimeout(() => {
        isTyping = false;
        if (chatSocket && chatSocket.readyState === WebSocket.OPEN) {
            chatSocket.send(JSON.stringify({ 'type': 'typing_status', 'is_typing': false }));
        }
    }, 2000);
});

// Nhấn Enter để gửi (Shift+Enter để xuống dòng)
chatInput.addEventListener('keydown', function(e) {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        chatForm.dispatchEvent(new Event('submit'));
    }
});

function updateSendButtonState() {
    if (chatInput.value.trim().length > 0 || pendingAttachment !== null) {
        chatSendBtn.removeAttribute('disabled');
        chatSendBtn.classList.add('text-accent');
        chatSendBtn.classList.remove('text-muted-custom');
    } else {
        chatSendBtn.setAttribute('disabled', 'true');
        chatSendBtn.classList.remove('text-accent');
        chatSendBtn.classList.add('text-muted-custom');
        chatInput.style.height = 'auto'; // Reset height
    }
}

// === CHAT SHARE MUSIC MODAL LOGIC ===
var chatShareMusicModalEl = document.getElementById('chatShareMusicModal');
var chatMusicSearchInput = document.getElementById('chatMusicSearchInput');
var chatShareMusicResults = document.getElementById('chatShareMusicResults');
var chatShareMusicTitle = document.getElementById('chatShareMusicTitle');

var musicSearchDebounce = null;

if (chatShareMusicModalEl) {
    
    // Khi mở modal, lấy danh sách gợi ý
    chatShareMusicModalEl.addEventListener('show.bs.modal', async function () {
        chatMusicSearchInput.value = '';
        chatShareMusicTitle.innerText = 'GỢI Ý CHO BẠN';
        chatShareMusicResults.innerHTML = '<div class="text-center text-muted-custom py-4"><div class="spinner-border spinner-border-sm"></div></div>';
        
        try {
            const res = await fetch('/api/v1/recommendations/for-you/');
            const data = await res.json();
            
            // Xử lý cả trường hợp data.data là mảng (nếu API cũ) hoặc object có .items (nếu API mới)
            const results = Array.isArray(data.data) ? data.data : (data.data?.items || []);
            
            if (data.success && results.length > 0) {
                renderMusicResults(results);
            } else {
                chatShareMusicResults.innerHTML = '<div class="text-center text-muted-custom py-3 small">Không có gợi ý nào. Hãy tìm kiếm...</div>';
            }
        } catch (e) {
            chatShareMusicResults.innerHTML = '<div class="text-danger text-center py-3 small">Lỗi kết nối.</div>';
            console.error('Fetch recommendations error:', e);
        }
    });
    
    // Tìm kiếm nhạc
    chatMusicSearchInput.addEventListener('input', function(e) {
        clearTimeout(musicSearchDebounce);
        const query = e.target.value.trim();
        
        if (!query) {
            // Có thể load lại gợi ý hoặc hiện rỗng
            chatShareMusicTitle.innerText = 'GỢI Ý CHO BẠN';
            chatShareMusicResults.innerHTML = '<div class="text-center text-muted-custom py-3 small">Gõ để tìm kiếm...</div>';
            return;
        }
        
        chatShareMusicTitle.innerText = 'KẾT QUẢ TÌM KIẾM';
        chatShareMusicResults.innerHTML = '<div class="text-center text-muted-custom py-4"><div class="spinner-border spinner-border-sm"></div></div>';
        
        musicSearchDebounce = setTimeout(async () => {
            try {
                const res = await fetch(`/api/v1/music/songs/?q=${encodeURIComponent(query)}`);
                const data = await res.json();
                
                const results = Array.isArray(data.data) ? data.data : (data.data?.items || []);
                
                if (data.success && results.length > 0) {
                    renderMusicResults(results);
                } else {
                    chatShareMusicResults.innerHTML = '<div class="text-center text-muted-custom py-3 small">Không tìm thấy kết quả phù hợp.</div>';
                }
            } catch (err) {
                chatShareMusicResults.innerHTML = '<div class="text-danger text-center py-3 small">Lỗi kết nối.</div>';
                console.error('Search songs error:', err);
            }
        }, 500);
    });
}

function renderMusicResults(songs) {
    chatShareMusicResults.replaceChildren();

    songs.forEach(song => {
        const item = document.createElement('div');
        item.className = 'd-flex align-items-center justify-content-between p-2 rounded';
        item.style.cursor = 'pointer';
        item.style.transition = 'background 0.2s';

        item.onmouseover = () => item.style.background = 'rgba(255,255,255,0.05)';
        item.onmouseout = () => item.style.background = 'transparent';

        const safeCover = getSafeMediaUrl(song.cover_image, DEFAULT_CHAT_MEDIA_COVER);
        const artist = song.artist?.display_name || 'Nghệ sĩ';

        item.onclick = () => {
            pendingAttachment = {
                type: 'song',
                id: song.id,
                title: song.title,
                cover: safeCover,
            };

            bootstrap.Modal.getInstance(chatShareMusicModalEl).hide();
            updateAttachmentPreview();
        };

        const row = document.createElement('div');
        row.className = 'd-flex align-items-center gap-3 overflow-hidden';

        const img = document.createElement('img');
        img.src = safeCover;
        img.className = 'rounded';
        img.style.width = '48px';
        img.style.height = '48px';
        img.style.objectFit = 'cover';

        const info = document.createElement('div');
        info.className = 'overflow-hidden';

        const titleEl = document.createElement('div');
        titleEl.className = 'text-truncate fw-bold text-white mb-1';
        titleEl.style.fontSize = '0.9rem';
        titleEl.textContent = song.title || '';

        const artistEl = document.createElement('div');
        artistEl.className = 'text-truncate text-white-50';
        artistEl.style.fontSize = '0.8rem';
        artistEl.textContent = artist;

        info.appendChild(titleEl);
        info.appendChild(artistEl);
        row.appendChild(img);
        row.appendChild(info);

        const sendIcon = document.createElement('i');
        sendIcon.className = 'bi bi-send text-accent fs-5';

        item.appendChild(row);
        item.appendChild(sendIcon);
        chatShareMusicResults.appendChild(item);
    });
}

function showTypingIndicator() {
    chatTypingIndicator.classList.remove('d-none');
    scrollToBottom();
}

function hideTypingIndicator() {
    chatTypingIndicator.classList.add('d-none');
}

function scrollToBottom() {
    chatBody.scrollTop = chatBody.scrollHeight;
}
})();
