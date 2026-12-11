// static/js/router.js - Bộ định tuyến SPA phía client giúp chuyển trang không làm gián đoạn trình phát nhạc
/* eslint-env browser, es6 */
/* global Promise, fetch, URL, DOMParser, bootstrap, AbortController */
(function () {
    "use strict";

    if (window.__pmRouterInitialized) return;
    window.__pmRouterInitialized = true;

    // ─── Config ─────────────────────────────────────────────────────────────────
    var EXCLUDED = ["/auth/", "/admin/", "/api/", "/static/", "/media/", "/health"];
    var INCLUDED = [
        "/library/", "/playlist/", "/explore/", "/mood/",
        "/profile/", "/settings/", "/notifications/", "/social/",
        "/search/", "/song/", "/feed/", "/chat/", "/album/"
    ];

    // Shell scripts – thuộc layout cố định, chỉ nạp 1 lần, không bao giờ chạy lại qua AJAX
    var SHELL = [
        "bootstrap.bundle.min.js", "main.js", "player.js",
        "router.js", "sidebar.js", "create_playlist.js",
        "chat.js", "friend_activity.js", "custom_select.js"
    ];

    var PREFETCH_TTL_MS = 30000;
    var PREFETCH_DEBOUNCE_MS = 150;
    var MAX_CONCURRENT_PREFETCH = 2;
    var CSS_LOAD_TIMEOUT_MS = 1500;
    var SCRIPT_TIMEOUT_MS = 8000;

    // Prefetch cache: url → { promise: Promise<string|null>, expiresAt: number }
    var _prefetchCache = {};
    var _activePrefetches = 0;
    var _prefetchTimer = null;

    var _navSeq = 0;
    window.__pmActiveNavSeq = 0;
    var _navController = null;

    // ─── Global Event Cleanup (SPA Fix) ─────────────────────────────────────────
    window.__pmPageListeners = window.__pmPageListeners || [];
    window.__pmWindowListeners = window.__pmWindowListeners || [];
    window.__pmExecutingPageScript = false;

    var _originalDocAEL = document.addEventListener;
    var _originalWinAEL = window.addEventListener;

    document.addEventListener = function(type, listener, options) {
        if (window.__pmExecutingPageScript && type !== "DOMContentLoaded") {
            window.__pmPageListeners.push({ type: type, listener: listener, options: options });
        }
        return _originalDocAEL.call(document, type, listener, options);
    };

    window.addEventListener = function(type, listener, options) {
        if (window.__pmExecutingPageScript && type !== "load") {
            window.__pmWindowListeners.push({ type: type, listener: listener, options: options });
        }
        return _originalWinAEL.call(window, type, listener, options);
    };

    function cleanupPageListeners() {
        if (window.__pmPageListeners) {
            window.__pmPageListeners.forEach(function(l) {
                document.removeEventListener(l.type, l.listener, l.options);
            });
            window.__pmPageListeners = [];
        }
        if (window.__pmWindowListeners) {
            window.__pmWindowListeners.forEach(function(l) {
                window.removeEventListener(l.type, l.listener, l.options);
            });
            window.__pmWindowListeners = [];
        }
    }

    function cleanupPageAssets() {
        document.querySelectorAll('script[data-pm-page-script="1"]').forEach(function(el) {
            el.remove();
        });
        document.querySelectorAll('style[data-pm-page-style="1"]').forEach(function(el) {
            el.remove();
        });
    }

    // ─── Helpers ────────────────────────────────────────────────────────────────
    function stripAssetHash(filename) {
        // Loại bỏ mã hash 12 ký tự hex của WhiteNoise CompressedManifestStaticFilesStorage
        return String(filename || "").replace(/\.[0-9a-f]{12}(\.(?:js|css))$/i, "$1");
    }

    function getCleanAssetName(src) {
        var raw = String(src || "").split("/").pop().split("?")[0].split("#")[0];
        return stripAssetHash(raw);
    }

    function shouldIntercept(url) {
        try {
            var p = new URL(url, window.location.origin);
            if (p.origin !== window.location.origin) return false;
            var path = p.pathname;
            for (var i = 0; i < EXCLUDED.length; i++) {
                if (path.startsWith(EXCLUDED[i])) return false;
            }
            if (path === "/") return true;
            for (var j = 0; j < INCLUDED.length; j++) {
                if (path === INCLUDED[j] || path.startsWith(INCLUDED[j])) return true;
            }
            return false;
        } catch (e) { return false; }
    }

    function isShell(src) {
        var fn = getCleanAssetName(src);
        for (var i = 0; i < SHELL.length; i++) {
            if (fn === SHELL[i]) return true;
        }
        return false;
    }

    function isExternal(src) {
        try {
            var p = new URL(src, window.location.origin);
            return p.origin !== window.location.origin;
        } catch (e) { return false; }
    }

    function withTimeout(promise, ms, fallbackValue) {
        return new Promise(function(resolve) {
            var settled = false;
            var timer = setTimeout(function() {
                if (!settled) {
                    settled = true;
                    resolve(fallbackValue);
                }
            }, ms);
            Promise.resolve(promise).then(function(val) {
                if (!settled) {
                    settled = true;
                    clearTimeout(timer);
                    resolve(val);
                }
            }).catch(function() {
                if (!settled) {
                    settled = true;
                    clearTimeout(timer);
                    resolve(fallbackValue);
                }
            });
        });
    }

    /**
     * Fetch a script's source, then execute it with a DOMContentLoaded shim
     * so that scripts using document.addEventListener('DOMContentLoaded', fn)
     * work correctly in AJAX navigation context.
     */
    var _scriptTextCache = {};
    function fetchAndRun(src, navSeq) {
        if (navSeq !== _navSeq) return Promise.resolve();
        var fetchPromise;
        if (_scriptTextCache[src]) {
            fetchPromise = Promise.resolve(_scriptTextCache[src]);
        } else {
            fetchPromise = withTimeout(
                fetch(src, { credentials: "same-origin", cache: "default" })
                    .then(function (r) {
                        if (!r.ok) throw new Error("Script fetch failed: " + r.status + " " + src);
                        return r.text();
                    })
                    .then(function (code) {
                        _scriptTextCache[src] = code;
                        return code;
                    }),
                SCRIPT_TIMEOUT_MS,
                null
            );
        }

        return fetchPromise
            .then(function (code) {
                if (!code || navSeq !== _navSeq) return;
                var s = document.createElement("script");
                s.setAttribute("data-pm-page-script", "1");
                s.textContent =
                    "(function(){\n" +
                    "var _oldExec = window.__pmExecutingPageScript;\n" +
                    "var _myNavSeq = " + Number(navSeq) + ";\n" +
                    "window.__pmExecutingPageScript = true;\n" +
                    "var _AEL=document.addEventListener;\n" +
                    "document.addEventListener=function(ev,fn,opts){\n" +
                    "  if(ev==='DOMContentLoaded'){setTimeout(function(){if(window.__pmActiveNavSeq===_myNavSeq){var _e2=window.__pmExecutingPageScript;window.__pmExecutingPageScript=true;try{fn();}finally{window.__pmExecutingPageScript=_e2;}}},0);return;}\n" +
                    "  return _AEL.call(document,ev,fn,opts);\n" +
                    "};\n" +
                    "try{" + code + "\n}finally{document.addEventListener=_AEL; window.__pmExecutingPageScript = _oldExec;}\n" +
                    "})();\n//# sourceURL=" + src + "\n";
                document.body.appendChild(s);
            })
            .catch(function (e) {
                console.warn("[Router] fetchAndRun failed:", src, e);
            });
    }

    /**
     * Execute external CDN script (not same-origin) — just append <script src>.
     */
    var _executedExternalScripts = {};
    function loadExternalScript(src) {
        return withTimeout(new Promise(function(resolve) {
            if (document.querySelector('script[src="' + src + '"]') || _executedExternalScripts[src]) {
                resolve(); return;
            }
            _executedExternalScripts[src] = true;
            var s = document.createElement("script");
            s.src = src;
            s.onload = resolve;
            s.onerror = resolve;
            document.body.appendChild(s);
        }), SCRIPT_TIMEOUT_MS, null);
    }

    function runInlineScript(code, navSeq) {
        if (navSeq !== undefined && navSeq !== _navSeq) return;
        var seqVal = (navSeq !== undefined) ? Number(navSeq) : _navSeq;
        var s = document.createElement("script");
        s.setAttribute("data-pm-page-script", "1");
        s.textContent =
            "(function(){\n" +
            "var _oldExec = window.__pmExecutingPageScript;\n" +
            "var _myNavSeq = " + seqVal + ";\n" +
            "window.__pmExecutingPageScript = true;\n" +
            "var _AEL=document.addEventListener;\n" +
            "document.addEventListener=function(ev,fn,opts){\n" +
            "  if(ev==='DOMContentLoaded'){setTimeout(function(){if(window.__pmActiveNavSeq===_myNavSeq)fn();},0);return;}\n" +
            "  return _AEL.call(document,ev,fn,opts);\n" +
            "};\n" +
            "try{" + code + "\n}finally{document.addEventListener=_AEL; window.__pmExecutingPageScript = _oldExec;}\n" +
            "})();";
        document.body.appendChild(s);
    }

    function ensureStylesheetsLoaded(doc) {
        var existingNames = {};
        document.head.querySelectorAll("link[rel=stylesheet]").forEach(function (lk) {
            var n = getCleanAssetName(lk.getAttribute("href") || lk.href);
            if (n) existingNames[n] = true;
        });

        var cssPromises = [];
        doc.querySelectorAll("link[rel=stylesheet]").forEach(function (lk) {
            var href = lk.getAttribute("href") || lk.href;
            var cleanName = getCleanAssetName(href);
            if (!cleanName || existingNames[cleanName]) return;
            existingNames[cleanName] = true;

            var fullHref;
            try { fullHref = new URL(href, window.location.origin).href; } catch (e) { fullHref = href; }

            var clone = lk.cloneNode();
            clone.setAttribute("data-pm-page-css", "1");

            // Chỉ đợi CSS nội bộ (same-origin); CSS CDN ngoài (vd Google Fonts) nạp bất đồng bộ không chặn chuyển trang
            if (!isExternal(fullHref)) {
                var p = withTimeout(new Promise(function (resolve) {
                    clone.onload = resolve;
                    clone.onerror = resolve;
                }), CSS_LOAD_TIMEOUT_MS, null);
                cssPromises.push(p);
            }
            document.head.appendChild(clone);
        });

        return Promise.all(cssPromises);
    }

    function updateActive(pathname) {
        document.querySelectorAll(".nav-link-custom").forEach(function (link) {
            var href = link.getAttribute("href");
            if (!href) return;
            var lp = href.split("?")[0];
            var active = lp === pathname ||
                (pathname !== "/" && pathname.startsWith(lp) && lp !== "/");
            link.classList.toggle("active", active);
        });
    }

    // ─── Loader bar ─────────────────────────────────────────────────────────────
    function showLoader() {
        var bar = document.getElementById("pm-nav-loader");
        if (!bar) {
            if (!document.getElementById("pm-loader-style")) {
                var st = document.createElement("style");
                st.id = "pm-loader-style";
                st.textContent = "@keyframes pmLoad{0%{width:5%}80%{width:80%}100%{width:88%}}";
                document.head.appendChild(st);
            }
            bar = document.createElement("div");
            bar.id = "pm-nav-loader";
            bar.style.cssText =
                "position:fixed;top:0;left:0;height:3px;z-index:99999;" +
                "background:linear-gradient(to right,#1db954,#5cffb0);" +
                "border-radius:0 2px 2px 0;display:none;transition:opacity 0.2s;";
            document.body.appendChild(bar);
        }
        bar.style.opacity = "1";
        bar.style.display = "block";
        bar.style.width = "5%";
        bar.style.animation = "pmLoad 0.8s ease forwards";
    }

    function hideLoader() {
        var bar = document.getElementById("pm-nav-loader");
        if (!bar) return;
        bar.style.animation = "none";
        bar.style.width = "100%";
        setTimeout(function () {
            bar.style.opacity = "0";
            setTimeout(function () { bar.style.display = "none"; bar.style.width = "5%"; bar.style.opacity = "1"; }, 200);
        }, 80);
    }

    // ─── Content transition ──────────────────────────────────────────────────────
    function fadeOut(el, cb) {
        el.style.transition = "opacity 0.12s ease";
        el.style.opacity = "0.4";
        setTimeout(cb, 120);
    }

    function fadeIn(el) {
        el.style.opacity = "0.4";
        requestAnimationFrame(function () {
            el.style.transition = "opacity 0.18s ease";
            el.style.opacity = "1";
            setTimeout(function () { el.style.transition = ""; }, 200);
        });
    }

    // ─── Prefetch (Debounce + TTL + Concurrency Limit) ──────────────────────────
    function prefetch(url) {
        if (!shouldIntercept(url)) return;
        var existing = _prefetchCache[url];
        if (existing && existing.expiresAt > Date.now()) return;
        if (_activePrefetches >= MAX_CONCURRENT_PREFETCH) return;

        _activePrefetches += 1;
        var p = fetch(url, {
            headers: { "X-Requested-With": "XMLHttpRequest" },
            credentials: "same-origin"
        })
        .then(function (r) {
            if (!r.ok || !shouldIntercept(r.url)) {
                delete _prefetchCache[url];
                return null;
            }
            return r.text();
        })
        .catch(function () {
            delete _prefetchCache[url];
            return null;
        })
        .finally(function () {
            _activePrefetches = Math.max(0, _activePrefetches - 1);
        });

        _prefetchCache[url] = {
            promise: p,
            expiresAt: Date.now() + PREFETCH_TTL_MS
        };
    }

    // ─── Core navigate ───────────────────────────────────────────────────────────
    function cleanupBootstrap() {
        if (typeof window.bootstrap !== 'undefined') {
            document.querySelectorAll('.offcanvas.show, .modal.show').forEach(function(el) {
                try {
                    var bsOffcanvas = window.bootstrap.Offcanvas.getInstance(el);
                    if (bsOffcanvas) {
                        el.classList.remove('show');
                        el.style.display = 'none';
                        bsOffcanvas.dispose();
                    }
                    var bsModal = window.bootstrap.Modal.getInstance(el);
                    if (bsModal) {
                        el.classList.remove('show');
                        el.style.display = 'none';
                        bsModal.dispose();
                    }
                } catch(e) {}
            });
        }
        document.querySelectorAll('.offcanvas-backdrop, .modal-backdrop').forEach(function(el) { el.remove(); });
        document.body.classList.remove('modal-open');
        document.body.style.overflow = '';
        document.body.style.paddingRight = '';
    }

    function navigate(url, push) {
        if (!shouldIntercept(url)) { window.location.href = url; return; }

        // Hủy điều hướng cũ nếu user bấm trang mới hoặc bấm Back/Forward liên tiếp
        if (_navController) {
            try { _navController.abort(); } catch (e) {}
        }
        var mySeq = ++_navSeq;
        window.__pmActiveNavSeq = mySeq;
        _navController = typeof AbortController !== "undefined" ? new AbortController() : null;
        var signal = _navController ? _navController.signal : undefined;

        if (window.__pmChatMainSocket) {
            try { window.__pmChatMainSocket.close(1000, "navigate"); } catch (e) {}
            window.__pmChatMainSocket = null;
        }
        if (window.feedSocket && String(url).indexOf("/feed/") === -1 && String(url).indexOf("/profile/") === -1) {
            try { window.feedSocket.close(1000, "navigate"); } catch (e) {}
            window.feedSocket = null;
        }

        showLoader();
        cleanupBootstrap();
        cleanupPageListeners();

        // Đóng các panel của player (Queue, Devices, Lyrics) để tránh block màn hình
        if (typeof window.closeAllPlayerPanels === 'function') {
            window.closeAllPlayerPanels();
        }

        var currMain = document.querySelector("main.main-content");

        // Start fade-out immediately (don't wait for fetch)
        var fadePromise = new Promise(function (resolve) {
            if (currMain) { fadeOut(currMain, resolve); }
            else { resolve(); }
        });

        // Get HTML — use valid prefetch cache if not expired
        var cached = _prefetchCache[url];
        delete _prefetchCache[url];
        var htmlPromise = (cached && cached.expiresAt > Date.now())
            ? cached.promise
            : fetch(url, {
                headers: { "X-Requested-With": "XMLHttpRequest" },
                credentials: "same-origin",
                cache: "no-store",
                signal: signal
            }).then(function (r) {
                if (!r.ok) throw new Error("HTTP " + r.status);
                if (!shouldIntercept(r.url)) {
                    console.warn("[Router] redirect fallback:", r.url);
                    window.location.href = r.url;
                    return Promise.reject("redirect");
                }
                return r.text();
            });

        Promise.all([htmlPromise, fadePromise])
            .then(function (results) {
                if (mySeq !== _navSeq) return Promise.reject("aborted");

                var html = results[0];
                if (!html) {
                    window.location.href = url;
                    return Promise.reject("redirect");
                }

                var doc = new DOMParser().parseFromString(html, "text/html");
                var newMain = doc.querySelector("main.main-content");
                currMain = document.querySelector("main.main-content");
                if (!newMain || !currMain) {
                    console.error("[Router] bad-structure fallback! newMain:", !!newMain, "currMain:", !!currMain);
                    window.location.href = url;
                    return Promise.reject("bad-structure");
                }

                // Chờ CSS trang mới tải xong trước khi swap DOM để tránh nhảy layout (FE-2)
                return ensureStylesheetsLoaded(doc).then(function () {
                    if (mySeq !== _navSeq) return Promise.reject("aborted");

                    // Dọn script và style inline của trang cũ
                    cleanupPageAssets();

                    // Swap Modals and Offcanvas (excluding global ones)
                    var globalIds = [
                        "playlistFormModal", "logoutConfirmModal", "addFriendModal",
                        "mobileMenuOffcanvas", "leftSidebar",
                        "createPostModal", "postFeelingModal", "postTagFriendsModal",
                        "postShareMusicModal", "commentPostModal",
                        "editPostModal", "deletePostModal"
                    ];
                    Array.from(document.querySelectorAll("body > .modal, body > .offcanvas, .app-container > .modal, .app-container > .offcanvas"))
                        .forEach(function (m) {
                            if (m.id && globalIds.indexOf(m.id) === -1) m.remove();
                        });
                    Array.from(doc.querySelectorAll("body > .modal, body > .offcanvas, .app-container > .modal, .app-container > .offcanvas"))
                        .forEach(function (m) {
                            if (m.id && globalIds.indexOf(m.id) === -1) {
                                var appContainer = document.querySelector(".app-container");
                                (appContainer || document.body).appendChild(m);
                            }
                        });

                    // Update title
                    var t = doc.querySelector("title");
                    if (t) document.title = t.textContent;

                    // Inject new head <style> blocks (page-specific inline CSS, đánh dấu để dọn ở lần sau)
                    var existingStyles = {};
                    document.head.querySelectorAll("style").forEach(function (st) {
                        existingStyles[st.textContent] = true;
                    });
                    doc.querySelectorAll("head style:not([id])").forEach(function (st) {
                        if (existingStyles[st.textContent]) return;
                        var clone = document.createElement("style");
                        clone.setAttribute("data-pm-page-style", "1");
                        clone.textContent = st.textContent;
                        document.head.appendChild(clone);
                    });

                    // Swap content & cập nhật URL ngay lập tức
                    currMain.innerHTML = newMain.innerHTML;
                    // Gỡ CSS của trang cũ không còn được trang mới sử dụng
                    var newCssNames = {};
                    doc.querySelectorAll("link[rel=stylesheet]").forEach(function (lk) {
                        var n = getCleanAssetName(lk.getAttribute("href") || lk.href);
                        if (n) newCssNames[n] = true;
                    });
                    document.head.querySelectorAll('link[data-pm-page-css="1"]').forEach(function (lk) {
                        var n = getCleanAssetName(lk.getAttribute("href") || lk.href);
                        if (!n || !newCssNames[n]) lk.remove();
                    });
                    fadeIn(currMain);
                    var sc = document.querySelector("main.main-content .content-scroll");
                    if (sc) sc.scrollTop = 0;
                    if (push) history.pushState({ url: url }, "", url);
                    updateActive(new URL(url, window.location.origin).pathname);

                    // Run inline scripts inside <main>
                    Array.from(currMain.querySelectorAll("script:not([src])")).forEach(function (s) {
                        runInlineScript(s.textContent, mySeq);
                    });

                    var chain = Promise.resolve();

                    Array.from(doc.querySelectorAll("main.main-content script[src]")).forEach(function (script) {
                        var src = script.getAttribute("src");
                        if (!src) return;
                        var fullSrc;
                        try { fullSrc = new URL(src, window.location.origin).href; } catch (e) { return; }
                        if (isShell(fullSrc)) return;
                        if (isExternal(fullSrc)) {
                            chain = chain.then(function () { return loadExternalScript(fullSrc); });
                        } else {
                            chain = chain.then(function () { return fetchAndRun(fullSrc, mySeq); });
                        }
                    });

                    var bodyScripts = Array.from(doc.querySelectorAll("body script")).filter(function(s) {
                        return !s.closest("main.main-content");
                    });

                    bodyScripts.forEach(function (script) {
                        var src = script.getAttribute("src");
                        if (src) {
                            var fullSrc;
                            try { fullSrc = new URL(src, window.location.origin).href; } catch (e) { return; }
                            if (isShell(fullSrc)) return;
                            if (isExternal(fullSrc)) {
                                chain = chain.then(function () { return loadExternalScript(fullSrc); });
                            } else {
                                chain = chain.then(function () { return fetchAndRun(fullSrc, mySeq); });
                            }
                        } else {
                            var code = script.textContent;
                            chain = chain.then(function () { runInlineScript(code, mySeq); });
                        }
                    });

                    return chain.then(function() {
                        if (mySeq !== _navSeq) return;
                        if (typeof window.bootstrap !== 'undefined') {
                            document.querySelectorAll('[data-bs-toggle="dropdown"]').forEach(function(el) {
                                try {
                                    var existing = bootstrap.Dropdown.getInstance(el);
                                    if (existing) existing.dispose();
                                    new bootstrap.Dropdown(el);
                                } catch(e) {}
                            });
                            document.querySelectorAll('[data-bs-toggle="offcanvas"]').forEach(function(el) {
                                try {
                                    var target = document.querySelector(el.dataset.bsTarget);
                                    if (target) bootstrap.Offcanvas.getOrCreateInstance(target);
                                } catch(e) {}
                            });
                        }
                    });
                });
            })
            .catch(function (err) {
                if (err === "aborted" || (err && err.name === "AbortError")) return;
                if (currMain) currMain.style.opacity = "1";
                if (err !== "redirect" && err !== "bad-structure") {
                    console.warn("[Router] fallback:", err);
                    window.location.href = url;
                }
            })
            .finally(function () {
                if (mySeq === _navSeq) {
                    hideLoader();
                    _navController = null;
                }
            });
    }

    // ─── Events ──────────────────────────────────────────────────────────────────

    // Click: intercept nav links
    document.addEventListener("click", function (e) {
        if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
        var link = e.target.closest("a[href]");
        if (!link) return;
        var href = link.getAttribute("href");
        if (!href || link.target === "_blank" || link.hasAttribute("download")) return;
        if (href.indexOf("javascript") === 0 || href.indexOf("#") === 0 ||
            href.indexOf("mailto:") === 0 || href.indexOf("tel:") === 0) return;
        var fullUrl;
        try { fullUrl = new URL(href, window.location.origin).href; } catch (e2) { return; }
        if (!shouldIntercept(fullUrl)) return;
        e.preventDefault();
        if (fullUrl === window.location.href) {
            navigate(fullUrl, false);
        } else {
            navigate(fullUrl, true);
        }
    });

    // Hover: debounced prefetch
    document.addEventListener("mouseover", function (e) {
        var link = e.target.closest("a[href]");
        if (!link) return;
        var href = link.getAttribute("href");
        if (!href || href.indexOf("javascript") === 0 || href.indexOf("#") === 0) return;
        var fullUrl;
        try { fullUrl = new URL(href, window.location.origin).href; } catch (e2) { return; }
        if (fullUrl === window.location.href) return;
        clearTimeout(_prefetchTimer);
        _prefetchTimer = setTimeout(function () {
            prefetch(fullUrl);
        }, PREFETCH_DEBOUNCE_MS);
    });

    // Back/Forward
    window.addEventListener("popstate", function (e) {
        navigate(e.state && e.state.url ? e.state.url : window.location.href, false);
    });

    // Push initial state so popstate works for first page
    history.replaceState({ url: window.location.href }, "", window.location.href);

    window.pmNavigate = navigate;
    window.pmPrefetch = prefetch;
    window.__pmRouterIsShell = isShell;
})();
