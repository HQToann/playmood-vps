// static/js/search.js - Logic tìm kiếm bài hát, nghệ sĩ, playlist và người dùng trên trang kết quả
document.addEventListener('DOMContentLoaded', async () => {
    const urlParams = new URLSearchParams(window.location.search);
    const q = urlParams.get('q') || '';
    
    if (q) {
        // Update header search input to reflect current query
        const searchInput = document.getElementById('topSearchInput');
        if (searchInput) {
            searchInput.value = q;
            const clearBtn = document.getElementById('clearSearchBtn');
            if (clearBtn) clearBtn.style.display = 'block';
        }
        
        document.getElementById('keywordDisplayError').textContent = q;
        await performSearch(q);
    } else {
        document.getElementById('loadingIndicator').style.display = 'none';
        document.getElementById('noResults').style.display = 'block';
        document.getElementById('keywordDisplayError').textContent = '...';
    }
});

var globalSearchData = { songs: [], artists: [], playlists: [], albums: [], users: [] };
var currentFilter = 'all';

async function performSearch(query) {
    const loadingEl = document.getElementById('loadingIndicator');
    const resultsAreaEl = document.getElementById('searchResultsArea');
    const noResultsEl = document.getElementById('noResults');
    try {
        const res = await fetch(`/api/v1/search/?q=${encodeURIComponent(query)}&limit=10`);
        const data = await res.json();

        if (!loadingEl || !document.body.contains(loadingEl)) return;
        loadingEl.style.display = 'none';

        if (data.success && data.data) {
            const songs = data.data.songs || [];
            const artists = data.data.artists || [];
            const playlists = data.data.playlists || [];
            const users = data.data.users || [];
            const albums = data.data.albums || [];

            if (songs.length > 0 || artists.length > 0 || playlists.length > 0 || users.length > 0 || albums.length > 0) {
                globalSearchData = { songs, artists, playlists, albums, users };
                applyFilter('all');
                if (resultsAreaEl) resultsAreaEl.style.display = 'block';
            } else {
                if (noResultsEl) noResultsEl.style.display = 'block';
            }
        } else {
            if (noResultsEl) noResultsEl.style.display = 'block';
        }
    } catch (err) {
        console.error('Search API error:', err);
        if (loadingEl && document.body.contains(loadingEl)) loadingEl.style.display = 'none';
        if (noResultsEl && document.body.contains(noResultsEl)) noResultsEl.style.display = 'block';
    }
}

window.applyFilter = function(type) {
    currentFilter = type;
    
    document.querySelectorAll('.filter-chip').forEach(btn => {
        if (btn.dataset.type === type) btn.classList.add('active');
        else btn.classList.remove('active');
    });
    
    renderFilteredResults();
}

function renderFilteredResults() {
    const { songs, artists, playlists, albums, users } = globalSearchData;
    
    let combinedUsers = [...artists];
    let uniqueUsers = [];
    let seenUserIds = new Set();
    combinedUsers.forEach(u => {
        let uid = u.user ? u.user.id : u.id;
        if (!seenUserIds.has(uid)) {
            seenUserIds.add(uid);
            uniqueUsers.push(u);
        }
    });

    const topCol = document.getElementById('topResultCol');
    const listCol = document.getElementById('listCol');
    const listTitle = document.getElementById('listTitle');
    
    if (currentFilter === 'all') {
        topCol.style.display = 'block';
        listCol.className = 'col-lg-7';
        listTitle.textContent = 'Bài hát';
        
        renderTopResult(songs, uniqueUsers, playlists, albums);
        renderList(songs.slice(0, 4), 'song');
    } else {
        topCol.style.display = 'none';
        listCol.className = 'col-lg-12';
        
        if (currentFilter === 'songs') {
            listTitle.textContent = 'Tất cả Bài hát';
            renderList(songs, 'song');
        } else if (currentFilter === 'artists') {
            listTitle.textContent = 'Nghệ sĩ';
            renderList(uniqueUsers, 'artist');
        } else if (currentFilter === 'playlists') {
            listTitle.textContent = 'Playlists';
            renderList(playlists, 'playlist');
        } else if (currentFilter === 'albums') {
            listTitle.textContent = 'Albums';
            renderList(albums, 'album');
        }
    }
}

function _pmEscapeHtml(val) {
    if (window.escapeHtml) return window.escapeHtml(val);
    if (val === null || val === undefined) return '';
    return String(val).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function _pmSafeUrl(url, fallback = '') {
    if (window.safeUrl) return window.safeUrl(url, fallback);
    if (!url) return fallback;
    const s = String(url).trim();
    return /^(https?:\/\/|\/(?!\/))/i.test(s) ? s : fallback;
}

function _bindSearchResultContainer(container) {
    if (!container || container.dataset.pmSearchDelegated) return;
    container.dataset.pmSearchDelegated = '1';
    container.addEventListener('click', (e) => {
        const actionBtn = e.target.closest('[data-search-action]');
        if (actionBtn) {
            e.stopPropagation();
            const act = actionBtn.dataset.searchAction;
            if (act === 'follow') {
                if (window.toggleFollowUser) window.toggleFollowUser(actionBtn.dataset.userId, actionBtn);
            } else if (act === 'play-album') {
                if (window.playAlbum) window.playAlbum(actionBtn.dataset.itemId, actionBtn.dataset.title);
            } else if (act === 'play-playlist') {
                if (window.playPlaylist) window.playPlaylist(actionBtn.dataset.itemId, e, actionBtn.dataset.title);
            } else if (act === 'add-queue') {
                if (window.addToQueue) window.addToQueue(actionBtn.dataset.itemId, actionBtn.dataset.title, actionBtn.dataset.artist, actionBtn.dataset.img, null, true);
                if (window.showToast) window.showToast('Đã thêm "' + (actionBtn.dataset.title || '') + '" vào danh sách chờ', 'success');
            } else if (act === 'go') {
                const u = actionBtn.dataset.navUrl;
                if (u) {
                    if (window.goToPage) window.goToPage(u);
                    else window.location.href = u;
                }
            }
            return;
        }
        const navCard = e.target.closest('[data-nav-url]');
        if (navCard) {
            const targetUrl = navCard.dataset.navUrl;
            if (window.goToPage) window.goToPage(targetUrl);
            else window.location.href = targetUrl;
        }
    });
}

function renderTopResult(songs, uniqueUsers, playlists, albums = []) {
    let topItem = null;
    let topType = '';
    
    if (uniqueUsers.length > 0) {
        topItem = uniqueUsers[0];
        topType = 'artist';
    } else if (albums.length > 0) {
        topItem = albums[0];
        topType = 'album';
    } else if (songs.length > 0) {
        topItem = songs[0];
        topType = 'song';
    } else if (playlists.length > 0) {
        topItem = playlists[0];
        topType = 'playlist';
    }

    const topContainer = document.getElementById('topResultContainer');
    if (!topContainer) return;
    _bindSearchResultContainer(topContainer);

    if (topItem) {
        let topHtml = '';
        if (topType === 'artist') {
            const fallbackAvatar = 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=200&q=80';
            const avatar = _pmSafeUrl(topItem.avatar || (topItem.user && topItem.user.avatar), fallbackAvatar);
            const name = topItem.display_name || topItem.username || 'Người dùng';
            // D7: Dùng result_type từ backend thay vì duck-typing stage_name
            const isArtist = topItem.result_type === 'artist' || topItem.role === 'artist';
            const subtitle = isArtist ? 'Nghệ sĩ' : 'Người dùng';

            const userId = topItem.user ? topItem.user.id : topItem.id;
            const profileLink = `/profile/${encodeURIComponent(userId)}`;
            
            let followBtnClass = "btn-outline-light text-white";
            let followBtnText = "Theo dõi";
            if (topItem.follow_status === 'following') {
                followBtnClass = "btn-light text-dark";
                followBtnText = "Đang theo dõi";
            } else if (topItem.follow_status === 'requested') {
                followBtnClass = "btn-light text-dark";
                followBtnText = "Đã yêu cầu";
            }
            
            topHtml = `
                <div class="top-result-card p-4 rounded-4 position-relative" style="background-color: var(--bg-card); cursor: pointer; transition: background 0.3s;" data-nav-url="${_pmEscapeHtml(profileLink)}">
                    <img src="${_pmEscapeHtml(avatar)}" alt="Avatar" class="rounded-circle mb-3 shadow" style="width: 100px; height: 100px; object-fit: cover;">
                    <h2 class="fw-bold text-white mb-2" style="font-size: 2rem; letter-spacing: -0.5px;">${_pmEscapeHtml(name)}</h2>
                    <div class="d-flex align-items-center gap-2">
                        <span class="badge rounded-pill text-black" style="background-color: rgba(255,255,255,0.8); font-weight: 600;">${_pmEscapeHtml(subtitle)}</span>
                    </div>
                    
                    <button type="button" class="btn ${followBtnClass} rounded-pill fw-bold position-absolute px-4 py-2" style="bottom: 24px; right: 24px;" data-search-action="follow" data-user-id="${_pmEscapeHtml(userId)}">
                        ${_pmEscapeHtml(followBtnText)}
                    </button>
                </div>
            `;
        } else if (topType === 'song') {
            const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=300&q=80';
            const img = _pmSafeUrl(topItem.cover_image, fallbackCover);
            const artistName = topItem.artist ? (topItem.artist.display_name || topItem.artist.username || 'Nghệ sĩ') : 'Nghệ sĩ';
            const songUrl = `/song/?id=${encodeURIComponent(topItem.id)}`;
            topHtml = `
                <div class="top-result-card p-4 rounded-4 position-relative" style="background-color: var(--bg-card); cursor: pointer; transition: background 0.3s;" data-nav-url="${_pmEscapeHtml(songUrl)}">
                    <img src="${_pmEscapeHtml(img)}" alt="Cover" class="rounded-2 mb-3 shadow" style="width: 100px; height: 100px; object-fit: cover;">
                    <h2 class="fw-bold text-white mb-2" style="font-size: 2rem; letter-spacing: -0.5px;">${_pmEscapeHtml(topItem.title)}</h2>
                    <div class="d-flex align-items-center gap-2">
                        <span class="text-muted-custom fw-semibold">${_pmEscapeHtml(artistName)}</span>
                    </div>
                    
                    <button type="button" class="btn-play-circle position-absolute" style="bottom: 24px; right: 24px;" data-search-action="go" data-nav-url="${_pmEscapeHtml(songUrl)}">
                        <i class="bi bi-play-fill fs-3" style="margin-left: 3px;"></i>
                    </button>
                </div>
            `;
        } else if (topType === 'album') {
            const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=300&q=80';
            const img = _pmSafeUrl(topItem.cover_image, fallbackCover);
            const artistName = topItem.artist ? (topItem.artist.display_name || topItem.artist.username || 'Nghệ sĩ') : 'Nghệ sĩ';
            const albumUrl = `/album/detail/?id=${encodeURIComponent(topItem.id)}`;
            topHtml = `
                <div class="top-result-card p-4 rounded-4 position-relative" style="background-color: var(--bg-card); cursor: pointer; transition: background 0.3s;" data-nav-url="${_pmEscapeHtml(albumUrl)}">
                    <img src="${_pmEscapeHtml(img)}" alt="Cover" class="rounded-2 mb-3 shadow" style="width: 100px; height: 100px; object-fit: cover;">
                    <h2 class="fw-bold text-white mb-2" style="font-size: 2rem; letter-spacing: -0.5px;">${_pmEscapeHtml(topItem.title)}</h2>
                    <div class="d-flex align-items-center gap-2">
                        <span class="badge rounded-pill text-black" style="background-color: rgba(255,255,255,0.8); font-weight: 600;">Album</span>
                        <span class="text-muted-custom fw-semibold">${_pmEscapeHtml(artistName)}</span>
                    </div>
                    
                    <button type="button" class="btn-play-circle position-absolute" style="bottom: 24px; right: 24px;" data-search-action="play-album" data-item-id="${_pmEscapeHtml(topItem.id)}" data-title="${_pmEscapeHtml(topItem.title)}">
                        <i class="bi bi-play-fill fs-3" style="margin-left: 3px;"></i>
                    </button>
                </div>
            `;
        } else if (topType === 'playlist') {
            const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=300&q=80';
            const img = _pmSafeUrl(topItem.cover_image, fallbackCover);
            const ownerName = topItem.owner ? (topItem.owner.display_name || topItem.owner.username || 'Người dùng') : 'Người dùng';
            const playlistUrl = `/playlist/detail/?id=${encodeURIComponent(topItem.id)}`;
            topHtml = `
                <div class="top-result-card p-4 rounded-4 position-relative" style="background-color: var(--bg-card); cursor: pointer; transition: background 0.3s;" data-nav-url="${_pmEscapeHtml(playlistUrl)}">
                    <img src="${_pmEscapeHtml(img)}" alt="Cover" class="rounded-2 mb-3 shadow" style="width: 100px; height: 100px; object-fit: cover;">
                    <h2 class="fw-bold text-white mb-2" style="font-size: 2rem; letter-spacing: -0.5px;">${_pmEscapeHtml(topItem.title)}</h2>
                    <div class="d-flex align-items-center gap-2">
                        <span class="badge rounded-pill text-black" style="background-color: rgba(255,255,255,0.8); font-weight: 600;">Playlist</span>
                        <span class="text-muted-custom fw-semibold">${_pmEscapeHtml(ownerName)}</span>
                    </div>
                    
                    <button type="button" class="btn-play-circle position-absolute" style="bottom: 24px; right: 24px;" data-search-action="play-playlist" data-item-id="${_pmEscapeHtml(topItem.id)}" data-title="${_pmEscapeHtml(topItem.title)}">
                        <i class="bi bi-play-fill fs-3" style="margin-left: 3px;"></i>
                    </button>
                </div>
            `;
        } else {
            topHtml = `<div class="top-result-card p-4 rounded-4" style="background-color: var(--bg-card);"><h2 class="text-white">${_pmEscapeHtml(topItem.title)}</h2></div>`;
        }
        topContainer.innerHTML = topHtml;
    } else {
        topContainer.innerHTML = '';
    }
}

function renderList(items, type) {
    let html = '';
    if (items.length > 0) {
        items.forEach(item => {
            if (type === 'song') {
                const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=100&q=80';
                const img = _pmSafeUrl(item.cover_image, fallbackCover);
                const artist = item.artist ? (item.artist.display_name || item.artist.username || 'Nghệ sĩ') : 'Nghệ sĩ';
                const songUrl = `/song/?id=${encodeURIComponent(item.id)}`;
                
                html += `
                    <div class="song-row d-flex align-items-center justify-content-between p-2 rounded-3" style="cursor: pointer;" data-nav-url="${_pmEscapeHtml(songUrl)}">
                        <div class="d-flex align-items-center gap-3 w-100">
                            <div class="song-cover-container">
                                <img src="${_pmEscapeHtml(img)}" alt="cover" class="w-100 h-100 rounded" style="object-fit: cover;">
                                <div class="play-icon-overlay">
                                    <i class="bi bi-play-fill"></i>
                                </div>
                            </div>
                            <div class="flex-grow-1 text-truncate pe-3">
                                <div class="text-white fw-semibold text-truncate" style="font-size: 1rem;">${_pmEscapeHtml(item.title)}</div>
                                <div class="text-muted-custom text-truncate" style="font-size: 0.85rem;">${_pmEscapeHtml(artist)}</div>
                            </div>
                        </div>
                        <div class="d-flex align-items-center gap-3">
                            <button type="button" class="btn btn-link text-muted-custom p-0 text-decoration-none" style="font-size: 1.2rem;" data-search-action="add-queue" data-item-id="${_pmEscapeHtml(item.id)}" data-title="${_pmEscapeHtml(item.title)}" data-artist="${_pmEscapeHtml(artist)}" data-img="${_pmEscapeHtml(img)}" title="Thêm vào danh sách chờ">
                                <i class="bi bi-plus-circle"></i>
                            </button>
                        </div>
                    </div>
                `;
            } else if (type === 'artist') {
                const fallbackAvatar = 'https://images.unsplash.com/photo-1535713875002-d1d0cf377fde?w=200&q=80';
                const avatar = _pmSafeUrl(item.avatar || (item.user && item.user.avatar), fallbackAvatar);
                const name = item.display_name || item.username || 'Người dùng';
                const isArtist = item.result_type === 'artist' || item.role === 'artist'; // D7: dùng result_type thay duck-typing
                const subtitle = isArtist ? 'Nghệ sĩ' : 'Người dùng';
                const userId = item.user ? item.user.id : item.id;
                const profileLink = `/profile/${encodeURIComponent(userId)}`;
                let followBtnClass = "btn-outline-light";
                let followBtnText = "Theo dõi";
                if (item.follow_status === 'following') {
                    followBtnClass = "btn-light text-dark";
                    followBtnText = "Đang theo dõi";
                } else if (item.follow_status === 'requested') {
                    followBtnClass = "btn-light text-dark";
                    followBtnText = "Đã yêu cầu";
                }
                
                html += `
                    <div class="song-row d-flex align-items-center justify-content-between p-2 rounded-3" style="cursor: pointer;" data-nav-url="${_pmEscapeHtml(profileLink)}">
                        <div class="d-flex align-items-center gap-3 w-100">
                            <div style="width: 48px; height: 48px; flex-shrink: 0;">
                                <img src="${_pmEscapeHtml(avatar)}" alt="Avatar" class="w-100 h-100 rounded-circle" style="object-fit: cover;">
                            </div>
                            <div class="flex-grow-1 text-truncate pe-3">
                                <div class="text-white fw-semibold text-truncate" style="font-size: 1rem;">${_pmEscapeHtml(name)}</div>
                                <div class="text-muted-custom text-truncate" style="font-size: 0.85rem;">${_pmEscapeHtml(subtitle)}</div>
                            </div>
                        </div>
                        <button type="button" class="btn ${followBtnClass} rounded-pill btn-sm fw-bold px-3 py-1" data-search-action="follow" data-user-id="${_pmEscapeHtml(userId)}" style="font-size: 0.8rem; border-color: rgba(255,255,255,0.3);">
                            ${_pmEscapeHtml(followBtnText)}
                        </button>
                    </div>
                `;
            } else if (type === 'playlist') {
                const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=100&q=80';
                const img = _pmSafeUrl(item.cover_image, fallbackCover);
                const ownerName = item.owner ? (item.owner.display_name || item.owner.username || 'Người dùng') : 'Người dùng';
                const playlistUrl = `/playlist/detail/?id=${encodeURIComponent(item.id)}`;
                html += `
                    <div class="song-row d-flex align-items-center justify-content-between p-2 rounded-3" style="cursor: pointer;" data-nav-url="${_pmEscapeHtml(playlistUrl)}">
                        <div class="d-flex align-items-center gap-3" style="width: 45%;">
                            <div class="song-cover-container">
                                <img src="${_pmEscapeHtml(img)}" alt="Cover" class="rounded-2" style="width: 100%; height: 100%; object-fit: cover;">
                            </div>
                            <div>
                                <div class="text-white fw-semibold text-truncate" style="font-size: 1rem;">${_pmEscapeHtml(item.title)}</div>
                                <div class="text-muted-custom text-truncate" style="font-size: 0.85rem;">${_pmEscapeHtml(ownerName)}</div>
                            </div>
                        </div>
                        <div class="d-flex align-items-center gap-3">
                            <div class="text-muted-custom hide-md" style="font-size: 0.9rem;">Playlist</div>
                            <button type="button" class="btn btn-link text-white p-0 text-decoration-none" style="font-size: 1.5rem;" data-search-action="play-playlist" data-item-id="${_pmEscapeHtml(item.id)}" data-title="${_pmEscapeHtml(item.title)}">
                                <i class="bi bi-play-circle"></i>
                            </button>
                        </div>
                    </div>
                `;
            } else if (type === 'album') {
                const fallbackCover = 'https://images.unsplash.com/photo-1518609878373-06d740f60d8b?w=100&q=80';
                const img = _pmSafeUrl(item.cover_image, fallbackCover);
                const artistName = item.artist ? (item.artist.display_name || item.artist.username || 'Nghệ sĩ') : 'Nghệ sĩ';
                const albumUrl = `/album/detail/?id=${encodeURIComponent(item.id)}`;
                html += `
                    <div class="song-row d-flex align-items-center justify-content-between p-2 rounded-3" style="cursor: pointer;" data-nav-url="${_pmEscapeHtml(albumUrl)}">
                        <div class="d-flex align-items-center gap-3 w-100">
                            <div style="width: 48px; height: 48px; flex-shrink: 0;">
                                <img src="${_pmEscapeHtml(img)}" alt="cover" class="w-100 h-100 rounded" style="object-fit: cover;">
                            </div>
                            <div class="flex-grow-1 text-truncate pe-3">
                                <div class="text-white fw-semibold text-truncate" style="font-size: 1rem;">${_pmEscapeHtml(item.title)}</div>
                                <div class="text-muted-custom text-truncate" style="font-size: 0.85rem;">Album • ${_pmEscapeHtml(artistName)}</div>
                            </div>
                        </div>
                        <div class="d-flex align-items-center gap-3">
                            <button type="button" class="btn btn-link text-white p-0 text-decoration-none" style="font-size: 1.5rem;" data-search-action="play-album" data-item-id="${_pmEscapeHtml(item.id)}" data-title="${_pmEscapeHtml(item.title)}">
                                <i class="bi bi-play-circle"></i>
                            </button>
                        </div>
                    </div>
                `;
            }
        });
    } else {
        html = '<div class="text-muted-custom">Không có kết quả nào khớp.</div>';
    }
    
    const songsContainer = document.getElementById('songsListContainer');
    if (songsContainer) {
        _bindSearchResultContainer(songsContainer);
        songsContainer.innerHTML = html;
    }
}
