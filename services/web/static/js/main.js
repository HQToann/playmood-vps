// static/js/main.js - Các tiện ích toàn cục (error logging, CSRF getCookie, helper UI dùng chung toàn site)
// Log lỗi JS rõ ràng (không nuốt lỗi thầm lặng để dễ phát hiện bug điều hướng/script)
if (!window.__pmGlobalErrorLogged) {
    window.__pmGlobalErrorLogged = true;
    window.addEventListener('error', function(e) {
        console.warn('[PlayMood JS Error]', e.message, '@', (e.filename || '') + ':' + (e.lineno || 0));
    });
}

// GLOBAL MODAL BACKDROP CLEANUP
// Fix lỗi màn hình đen khi đóng Modal trong khi Chat popup đang mở.
// Bootstrap không tự xóa backdrop nếu có nhiều lớp overlay.
if (!window.__pmModalCleanupBound) {
    window.__pmModalCleanupBound = true;
    document.addEventListener('hidden.bs.modal', function () {
        // Nếu không còn modal nào đang mở → dọn dẹp backdrop bị kẹt
        if (!document.querySelector('.modal.show')) {
            document.querySelectorAll('.modal-backdrop').forEach(el => el.remove());
            document.body.classList.remove('modal-open');
            document.body.style.removeProperty('overflow');
            document.body.style.removeProperty('padding-right');
        }
    });
}

// Global navigation wrapper to use AJAX router if available
window.goToPage = function(url) {
    if (window.pmNavigate) {
        window.pmNavigate(url, true);
    } else {
        window.location.href = url;
    }
};

// Global reload wrapper
window.pmReload = function() {
    if (window.pmNavigate) {
        window.pmNavigate(window.location.pathname + window.location.search, false);
    } else {
        window.location.reload();
    }
};

// Managed WebSocket wrapper: tự động reconnect với exponential backoff, bỏ qua close sạch hoặc lỗi auth 4001/4003
window.pmCreateManagedWebSocket = function(url, options = {}) {
    const baseDelay = options.baseDelay || 1000;
    const maxDelay = options.maxDelay || 30000;
    const authCloseCodes = new Set(options.authCloseCodes || [4001, 4003]);
    let socket = null;
    let attempt = 0;
    let reconnectTimer = null;
    let heartbeatTimer = null;
    let closedManually = false;

    function stopHeartbeat() {
        if (heartbeatTimer) {
            clearInterval(heartbeatTimer);
            heartbeatTimer = null;
        }
    }

    function clearTimers() {
        if (reconnectTimer) {
            clearTimeout(reconnectTimer);
            reconnectTimer = null;
        }
        stopHeartbeat();
    }

    function connect() {
        if (closedManually) return;
        const ws = new WebSocket(url);
        socket = ws;

        ws.onopen = function(e) {
            attempt = 0;
            stopHeartbeat();
            if (options.heartbeatIntervalMs && options.heartbeatPayload) {
                heartbeatTimer = setInterval(() => {
                    if (socket && socket.readyState === WebSocket.OPEN) {
                        socket.send(JSON.stringify(options.heartbeatPayload));
                    }
                }, options.heartbeatIntervalMs);
            }
            if (typeof options.onopen === 'function') options.onopen(e, ws);
        };

        ws.onmessage = function(e) {
            if (typeof options.onmessage === 'function') options.onmessage(e, ws);
        };

        ws.onerror = function(err) {
            if (typeof options.onerror === 'function') options.onerror(err, ws);
        };

        ws.onclose = function(e) {
            stopHeartbeat();
            if (typeof options.onclose === 'function') options.onclose(e, ws);
            if (closedManually || e.wasClean || authCloseCodes.has(e.code)) {
                return;
            }
            const delay = Math.min(maxDelay, baseDelay * Math.pow(2, attempt)) + Math.floor(Math.random() * 500);
            attempt += 1;
            reconnectTimer = setTimeout(connect, delay);
        };
    }

    connect();

    return {
        send(data) {
            if (socket && socket.readyState === WebSocket.OPEN) {
                socket.send(data);
            }
        },
        close(code, reason) {
            closedManually = true;
            clearTimers();
            if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
                socket.close(code, reason);
            }
        },
        get readyState() {
            if (socket) return socket.readyState;
            return reconnectTimer ? WebSocket.CONNECTING : WebSocket.CLOSED;
        },
    };
};

// main.js
// Common JS code for PlayMood

document.addEventListener('DOMContentLoaded', () => {
    if (window.__pmMainInitialized) return;
    window.__pmMainInitialized = true;

    const protocol = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
    if (!(window.__pmOnlineUserIds instanceof Set)) {
        window.__pmOnlineUserIds = new Set();
    }

    function connectNotifSocket() {
        if (window.pmNotifManaged) return window.pmNotifManaged;
        window.pmNotifManaged = window.pmCreateManagedWebSocket(
            protocol + window.location.host + '/ws/notifications/',
            {
                onmessage(e) {
                    const data = JSON.parse(e.data);
                    if (data.message === 'new_notification') {
                        const notif = data.notification;

                        // Cập nhật số đếm chuông
                        document.querySelectorAll('.bell-badge').forEach(b => {
                            let count = parseInt(b.textContent) || 0;
                            count += 1;
                            b.textContent = count > 99 ? '99+' : count;
                            b.style.display = 'inline-block';

                            const icon = b.parentElement.querySelector('i');
                            if (icon) {
                                icon.classList.remove('bi-bell');
                                icon.classList.add('bi-bell-fill', 'text-white');
                            }
                        });

                        // Hiển thị Toast
                        if (window.showToast) {
                            let shortMsg = notif.message.length > 50 ? notif.message.substring(0, 47) + '...' : notif.message;
                            window.showToast(shortMsg, true);
                        }
                    } else if (data.message === 'new_chat_message') {
                        const notif = data.notification || {};
                        if (window.showToast) {
                            // Render thuần bằng DOM textContent (chống XSS)
                            window.showToast(notif.message || '', true, notif.title || '');
                        }
                    }
                },
                onerror(err) {
                    console.error('Notification WebSocket error:', err);
                },
                onclose(e) {
                    if (!e.wasClean && e.code !== 4001 && e.code !== 4003) {
                        console.warn('WebSocket thông báo bị đứt, đang tự động kết nối lại...');
                    }
                },
            }
        );
        return window.pmNotifManaged;
    }

    function connectGlobalPresenceSocket() {
        if (window.pmGlobalPresenceManaged) return window.pmGlobalPresenceManaged;
        window.pmGlobalPresenceManaged = window.pmCreateManagedWebSocket(
            protocol + window.location.host + '/ws/chat/global/',
            {
                heartbeatIntervalMs: 25000,
                heartbeatPayload: { type: 'heartbeat' },
                onmessage(e) {
                    let data;
                    try {
                        data = JSON.parse(e.data);
                    } catch (_) {
                        return;
                    }
                    if (data.type === 'presence_snapshot' && Array.isArray(data.online_user_ids)) {
                        window.__pmOnlineUserIds = new Set(data.online_user_ids.map(String));
                        window.__pmPresenceReady = true;
                        window.dispatchEvent(new CustomEvent('playmood:presence_snapshot', {
                            detail: { onlineUserIds: Array.from(window.__pmOnlineUserIds) },
                        }));
                    } else if (data.type === 'presence_update' && data.user_id !== undefined) {
                        const uid = String(data.user_id);
                        const isOnline = data.status === 'online';
                        if (isOnline) {
                            window.__pmOnlineUserIds.add(uid);
                        } else {
                            window.__pmOnlineUserIds.delete(uid);
                        }
                        window.__pmPresenceReady = true;
                        window.dispatchEvent(new CustomEvent('playmood:presence_update', {
                            detail: { user_id: uid, status: data.status },
                        }));
                    }
                },
                onerror(err) {
                    console.error('Global Presence WebSocket error:', err);
                },
            }
        );
        return window.pmGlobalPresenceManaged;
    }

    function startRealtimeSockets() {
        if (window.__pmRealtimeBootstrapped) return;
        window.__pmRealtimeBootstrapped = true;
        connectNotifSocket();
        connectGlobalPresenceSocket();
    }

    if (window.CURRENT_USER_AUTHENTICATED === true) {
        startRealtimeSockets();
    }

    // 1. Fetch unread notifications count globally
    fetch('/api/v1/notifications/unread-count/', {
        headers: { 'Accept': 'application/json' }
    })
    .then(res => {
        if (res.ok) return res.json();
        throw new Error('Not authenticated');
    })
    .then(data => {
        startRealtimeSockets();
        const count = data.data?.unread_count || 0;
        document.querySelectorAll('.bell-badge').forEach(b => {
            b.textContent = count > 99 ? '99+' : count;
            b.style.display = count > 0 ? 'inline-block' : 'none';
            
            // Revert any previously set inline styles just in case
            b.style.top = '';
            b.style.right = '';
            b.style.left = '';
            b.style.transform = '';
            
            // Change bell icon to solid white if there are notifications
            // The icon is now wrapped in a div, so we need to find it correctly
            const icon = b.parentElement.querySelector('i');
            if (icon) {
                if (count > 0) {
                    icon.classList.remove('bi-bell');
                    icon.classList.add('bi-bell-fill', 'text-white');
                } else {
                    icon.classList.remove('bi-bell-fill', 'text-white');
                    icon.classList.add('bi-bell');
                }
            }
        });
    })
    .catch(() => {
        // Do nothing if not authenticated
    });
});



// Global logout handler
async function handleLogout(event) {
    if (event) {
        event.preventDefault();
        const btn = event.currentTarget;
        const originalText = btn.innerHTML;
        btn.innerHTML = '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span> Đang xử lý...';
        btn.disabled = true;
    }
    
    try {
        const response = await fetch('/api/v1/auth/logout/', {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCookie('csrftoken'),
                'Content-Type': 'application/json'
            }
        });
        
        if (response.ok) {
            if (window.pmNotifManaged) window.pmNotifManaged.close(1000, 'logout');
            if (window.pmGlobalPresenceManaged) window.pmGlobalPresenceManaged.close(1000, 'logout');
            window.location.href = '/auth/login/';
        } else {
            console.error('Logout failed');
            if (window.showToast) {
                window.showToast('Đăng xuất thất bại, vui lòng thử lại.', false);
            } else {
                alert('Đăng xuất thất bại, vui lòng thử lại.');
            }
            if (event) {
                const btn = event.currentTarget;
                btn.innerHTML = 'Đăng xuất';
                btn.disabled = false;
            }
        }
    } catch (error) {
        console.error('Error during logout:', error);
        if (window.showToast) {
            window.showToast('Có lỗi xảy ra, vui lòng thử lại.', false);
        } else {
            alert('Có lỗi xảy ra, vui lòng thử lại.');
        }
        if (event) {
            const btn = event.currentTarget;
            btn.innerHTML = 'Đăng xuất';
            btn.disabled = false;
        }
    }
}

// Helper to get CSRF token
function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== '') {
        const cookies = document.cookie.split(';');
        for (let i = 0; i < cookies.length; i++) {


            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === (name + '=')) {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}

// Global Toggle Password Visibility
window.togglePasswordVisibility = function(inputId, icon) {
    const input = document.getElementById(inputId);
    if (!input) return;
    if (input.type === 'password') {
        input.type = 'text';
        icon.classList.remove('bi-eye-slash');
        icon.classList.add('bi-eye');
    } else {
        input.type = 'password';
        icon.classList.remove('bi-eye');
        icon.classList.add('bi-eye-slash');
    }
};

// Global Toast Notification (luôn render qua textContent, không nhận HTML thô)
window.showToast = function(msg, isSuccess = true, title = '') {
    let toastContainer = document.getElementById('global-toast-container');
    if (!toastContainer) {
        toastContainer = document.createElement('div');
        toastContainer.id = 'global-toast-container';
        toastContainer.className = 'toast-container position-fixed bottom-0 end-0 p-3';
        toastContainer.style.zIndex = '9999';
        document.body.appendChild(toastContainer);
    }

    const isError = (isSuccess === false || isSuccess === 'error' || isSuccess === 'danger');
    const isWarn = (isSuccess === 'warning');
    const bgClass = isError ? 'bg-danger' : (isWarn ? 'bg-warning text-dark' : 'bg-success text-white');

    const toastElem = document.createElement('div');
    toastElem.className = `toast align-items-center border-0 ${bgClass}`;
    toastElem.setAttribute('role', 'alert');
    toastElem.setAttribute('aria-live', 'assertive');
    toastElem.setAttribute('aria-atomic', 'true');

    const flexWrap = document.createElement('div');
    flexWrap.className = 'd-flex';

    const toastBody = document.createElement('div');
    toastBody.className = 'toast-body fw-bold';
    if (title && typeof title === 'string') {
        const strong = document.createElement('strong');
        strong.textContent = title;
        toastBody.appendChild(strong);
        toastBody.appendChild(document.createElement('br'));
    }
    toastBody.appendChild(document.createTextNode(msg === undefined || msg === null ? '' : String(msg)));

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = isWarn ? 'btn-close me-2 m-auto' : 'btn-close btn-close-white me-2 m-auto';
    closeBtn.setAttribute('data-bs-dismiss', 'toast');
    closeBtn.setAttribute('aria-label', 'Close');

    flexWrap.appendChild(toastBody);
    flexWrap.appendChild(closeBtn);
    toastElem.appendChild(flexWrap);

    toastContainer.appendChild(toastElem);
    if (typeof bootstrap === 'undefined' || !bootstrap.Toast) {
        toastElem.classList.add('show');
        closeBtn.addEventListener('click', () => toastElem.remove());
        setTimeout(() => toastElem.remove(), 3000);
        return;
    }

    const toast = new bootstrap.Toast(toastElem, { delay: 3000 });

    toastElem.addEventListener('hidden.bs.toast', () => {
        toastElem.remove();
    });

    toast.show();
};

// Escape HTML & sanitize URL dùng chung cho mọi template JS chống Stored XSS
window.escapeHtml = function(val) {
    if (val === null || val === undefined) return '';
    return String(val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
};

window.safeUrl = function(url, fallback = '') {
    if (!url) return fallback;
    const s = String(url).trim();
    if (/^(https?:\/\/|\/(?!\/))/i.test(s)) return s;
    return fallback;
};

// Global Time Ago Formatter
window.timeAgo = function(isoString) {
    if (!isoString) return '';
    const now = new Date();
    const past = new Date(isoString);
    const diffMs = now - past;
    const diffSec = Math.floor(diffMs / 1000);
    const diffMin = Math.floor(diffSec / 60);
    const diffHour = Math.floor(diffMin / 60);
    const diffDay = Math.floor(diffHour / 24);

    if (diffSec < 60) return 'Vừa xong';
    if (diffMin < 60) return `${diffMin} phút trước`;
    if (diffHour < 24) return `${diffHour} giờ trước`;
    if (diffDay < 7) return `${diffDay} ngày trước`;
    return past.toLocaleDateString('vi-VN');
};

// Global Format Time (seconds -> mm:ss)
window.formatTime = function(s) {
    if (isNaN(s)) return '0:00';
    const m = Math.floor(s / 60);
    const sec = Math.floor(s % 60);
    return `${m}:${sec < 10 ? '0' : ''}${sec}`;
};

// Global toggle follow user
window.toggleFollowUser = async function(userId, btnElement) {
    // Fallback to checking undefined just in case
    if (window.USER_IS_AUTHENTICATED === false || window.CURRENT_USER_AUTHENTICATED === false) {
        window.location.href = window.LOGIN_URL || '/auth/login/';
        return;
    }
    
    const originalText = btnElement.innerText;
    btnElement.disabled = true;
    btnElement.innerText = '...';
    
    function getCsrf() {
        if (typeof getCookie === 'function') return getCookie('csrftoken');
        const match = document.cookie.match(new RegExp('(^| )csrftoken=([^;]+)'));
        return match ? match[2] : '';
    }
    
    try {
        const res = await fetch(`/api/v1/social/users/${userId}/follow/`, {
            method: 'POST',
            headers: {
                'X-CSRFToken': getCsrf(),
                'Content-Type': 'application/json'
            }
        });
        
        const data = await res.json();
        if (data.success) {
            if (data.data.status === 'following') {
                btnElement.innerText = 'Đang theo dõi';
                btnElement.classList.remove('btn-outline-light', 'text-white');
                btnElement.classList.add('btn-light', 'text-dark');
            } else if (data.data.status === 'requested') {
                btnElement.innerText = 'Đã yêu cầu';
                btnElement.classList.remove('btn-outline-light', 'text-white');
                btnElement.classList.add('btn-light', 'text-dark');
            } else {
                btnElement.innerText = 'Theo dõi';
                btnElement.classList.remove('btn-light', 'text-dark');
                btnElement.classList.add('btn-outline-light', 'text-white');
            }
        } else {
            if (window.showToast) {
                window.showToast(data.error?.message || 'Lỗi xử lý yêu cầu', false);
            } else {
                alert(data.error?.message || 'Lỗi xử lý yêu cầu');
            }
            btnElement.innerText = originalText;
        }
    } catch (err) {
        console.error(err);
        if (window.showToast) {
            window.showToast('Lỗi kết nối', false);
        } else {
            alert('Lỗi kết nối');
        }
        btnElement.innerText = originalText;
    } finally {
        btnElement.disabled = false;
    }
};

// Global open add to playlist (fallback to redirecting to song details since there's no global modal)
window.openAddToPlaylistModal = function(songId) {
    if (window.goToPage) {
        window.goToPage(`/song/?id=${songId}`);
    } else {
        window.location.href = `/song/?id=${songId}`;
    }
};

// Global play album logic
window.playAlbum = async function(albumId, albumTitle = 'Album') {
    try {
        let contextName = albumTitle;
        if (contextName === 'Album') {
            try {
                const alRes = await fetch(`/api/v1/music/albums/${albumId}/`);
                const alData = await alRes.json();
                if (alData.success && alData.data) {
                    contextName = alData.data.title || 'Album';
                }
            } catch(e) {}
        }

        const res  = await fetch(`/api/v1/music/albums/${albumId}/songs/`);
        const data = await res.json();
        if (!data.success) { 
            if (window.showToast) window.showToast('Không thể tải album', 'error');
            return; 
        }

        const songs = data.data.items || [];
        if (songs.length === 0) {
            if (window.showToast) window.showToast('Album chưa có bài hát nào', 'error');
            return;
        }

        /* Phát bài đầu tiên qua window.playSong */
        const firstSongId = songs[0].song.id;
        if (typeof window.playSong === 'function') {
            // Xoá sạch danh sách chờ hiện tại trước khi phát album
            if (typeof window._songQueue !== 'undefined') {
                window._songQueue = [];
                localStorage.setItem('pm_queue', JSON.stringify(window._songQueue));
            }

            window.playSong(firstSongId, null, false, true);
            
            // Append rest to queue
            let rest = songs.slice(1);
            
            // Xáo trộn nếu đang bật chế độ ngẫu nhiên
            const isShuffle = localStorage.getItem("pm_shuffle") === "true";
            if (isShuffle && rest.length > 0) {
                for (let i = rest.length - 1; i > 0; i--) {
                    const j = Math.floor(Math.random() * (i + 1));
                    [rest[i], rest[j]] = [rest[j], rest[i]];
                }
            }

            rest.forEach(item => {
                const s = item.song;
                const artistName = s.artist ? (s.artist.display_name || s.artist.username || 'Unknown') : 'Unknown';
                if (window.addToQueue) {
                    window.addToQueue(s.id, s.title, artistName, s.cover_image, `Nội dung tiếp theo từ ${contextName}`, true);
                }
            });
        } else {
            if (window.showToast) window.showToast('Player chưa sẵn sàng', 'error');
        }
    } catch (err) {
        console.error('playAlbum:', err);
        if (window.showToast) window.showToast('Lỗi kết nối', 'error');
    }
};
