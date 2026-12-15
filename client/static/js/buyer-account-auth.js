/* Public browsing stays available; private account controls need a live session. */
(function (root) {
    'use strict';
    var header = document.getElementById('buyer-topbar');
    if (!header) return;
    var login = document.getElementById('buyer-login');
    var menu = document.getElementById('user-menu');
    var dropdown = document.getElementById('user-dropdown');
    var trigger = document.getElementById('user-trigger');
    var status = document.getElementById('buyer-auth-status');
    var retry = document.getElementById('buyer-auth-retry');
    if (!login || !menu || !status || !retry) return;
    var generation = 0, state = 'guest';
    var destinations = ['/buyer_dashboard.html', '/merchant_dashboard.html',
        '/admin_panel.html', '/admin_users.html', '/admin_agents.html'];
    var texts = {
        zh: {login: '请登录', workspace: '返回工作台', checking: '正在确认登录状态…',
            expired: '登录已失效，请重新登录。', unavailable: '暂时无法确认登录状态。', retry: '重试'},
        en: {login: 'Sign in', workspace: 'Back to workspace', checking: 'Checking sign-in…',
            expired: 'Your session is no longer valid. Please sign in.', unavailable: 'Could not verify your session.', retry: 'Retry'},
        ar: {login: 'تسجيل الدخول', workspace: 'العودة إلى لوحة العمل', checking: 'جار التحقق من الجلسة…',
            expired: 'انتهت صلاحية الجلسة. يرجى تسجيل الدخول.', unavailable: 'تعذر التحقق من الجلسة.', retry: 'إعادة المحاولة'}
    };
    function token() {
        try { return root.AuthStorage && root.AuthStorage.getToken() || ''; }
        catch (_) { return ''; }
    }
    function language() {
        try { return texts[localStorage.getItem('buyer_lang')] || texts.zh; }
        catch (_) { return texts.zh; }
    }
    function paint(message) {
        var t = language();
        header.dataset.authState = state;
        menu.hidden = state !== 'signed-in';
        login.hidden = state === 'signed-in';
        login.textContent = state === 'other-workspace' ? t.workspace : t.login;
        retry.textContent = t.retry;
        retry.hidden = state !== 'unavailable';
        status.textContent = message ? t[message] : '';
        status.hidden = !message;
        header.setAttribute('aria-busy', state === 'checking' ? 'true' : 'false');
        if (state !== 'signed-in') {
            if (dropdown) {
                dropdown.classList.remove('is-open');
                dropdown.setAttribute('aria-hidden', 'true');
                dropdown.inert = true;
            }
            if (trigger) trigger.setAttribute('aria-expanded', 'false');
            var count = document.getElementById('cart-count');
            if (count) count.textContent = '0';
        }
        header.dataset.authMessage = message || '';
    }
    async function refresh() {
        var revision = ++generation, current = token();
        login.href = '/login.html';
        if (!current) { state = 'guest'; paint(); return; }
        state = 'checking'; paint('checking');
        try {
            var response = await fetch('/v1/users/session', {
                headers: {Authorization: 'Bearer ' + current}, cache: 'no-store'
            });
            if (revision !== generation) return;
            if (token() !== current) return refresh();
            if (response.status === 401 || response.status === 403) {
                try { root.AuthStorage.clear(); } catch (_) { /* Storage may be unavailable. */ }
                state = 'guest'; paint('expired'); return;
            }
            if (!response.ok) throw new Error('session-unavailable');
            var access = await response.json();
            if (revision !== generation) return;
            if (token() !== current) return refresh();
            if (!access || access.code !== 200 || destinations.indexOf(access.redirect_url) < 0) {
                throw new Error('invalid-session-projection');
            }
            state = access.redirect_url === '/buyer_dashboard.html' ? 'signed-in' : 'other-workspace';
            login.href = access.redirect_url;
            paint();
            if (state === 'signed-in') {
                try {
                    var count = document.getElementById('cart-count');
                    var saved = root.AuthStorage.getCount();
                    if (count && /^\d+$/.test(String(saved))) count.textContent = String(saved);
                } catch (_) { /* Count is optional display state. */ }
            }
        } catch (_) {
            if (revision !== generation) return;
            if (token() !== current) return refresh();
            state = 'unavailable'; paint('unavailable');
        }
    }
    retry.addEventListener('click', refresh);
    root.addEventListener('pageshow', refresh);
    root.addEventListener('focus', refresh);
    root.addEventListener('storage', refresh);
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') refresh();
    });
    document.addEventListener('buyer:language-change', function () { paint(header.dataset.authMessage); });
    refresh();
})(window);
