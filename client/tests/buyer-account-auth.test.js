const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

function harness(options = {}) {
    const nodes = {};
    for (const id of ['buyer-topbar', 'buyer-login', 'user-menu', 'user-dropdown', 'user-trigger', 'buyer-auth-status', 'buyer-auth-retry', 'cart-count']) {
        nodes[id] = { hidden: false, textContent: '', href: '', dataset: {}, attrs: {}, listeners: {},
            setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
            classList: { remove() {} }, addEventListener(k, fn) { this.listeners[k] = fn; } };
    }
    let token = options.token || null, cleared = false;
    const events = {}, calls = [];
    const context = { document: { readyState: 'complete', visibilityState: 'visible',
            getElementById: id => nodes[id], addEventListener(k, fn) { events[k] = fn; } },
        localStorage: { getItem: () => options.lang || 'zh' },
        AuthStorage: { getToken() { if (options.storageThrows) throw Error('storage denied'); return token; },
            getCount: () => '9', clear() { cleared = true; token = null; } },
        fetch: async (url, init) => { calls.push({ url, init }); if (options.fail) throw Error('offline');
            return { status: options.status || 200, ok: (options.status || 200) < 400,
                json: async () => ({code: 200, redirect_url: options.redirect || '/buyer_dashboard.html', roles: [], permissions: []}) }; },
        addEventListener(k, fn) { events[k] = fn; } };
    context.window = context;
    const file = path.join(__dirname, '../static/js/buyer-account-auth.js');
    if (fs.existsSync(file)) vm.runInNewContext(fs.readFileSync(file, 'utf8'), context);
    return { nodes, context, calls, events, cleared: () => cleared, setToken: v => {token = v;} };
}
const flush = () => new Promise(resolve => setImmediate(resolve));

test('shared header starts with a visible login link and hidden account menu', () => {
    const html = fs.readFileSync(path.join(__dirname, '../templates/buyer_header.html'), 'utf8');
    assert.match(html, /id="buyer-login"/);
    assert.match(html, /id="user-menu"[^>]*\bhidden/);
});
test('guest or denied session storage shows login without fetching a session', async () => {
    for (const options of [{}, {storageThrows: true}]) {
        const app = harness(options); await flush();
        assert.equal(app.nodes['user-menu'].hidden, true);
        assert.equal(app.nodes['buyer-login'].hidden, false);
        assert.equal(app.nodes['buyer-login'].textContent, '请登录');
        assert.equal(app.nodes['cart-count'].textContent, '0');
        assert.equal(app.calls.length, 0);
    }
});
test('account menu is shown only after successful server session validation', async () => {
    const app = harness({token: 'synthetic-token'});
    assert.equal(app.nodes['user-menu'].hidden, true);
    await flush();
    assert.equal(app.nodes['user-menu'].hidden, false);
    assert.equal(app.nodes['buyer-login'].hidden, true);
    assert.equal(app.calls[0].url, '/v1/users/session');
    assert.equal(app.calls[0].init.cache, 'no-store');
});
test('expired or disabled identity clears this tab and shows a login message', async () => {
    for (const status of [401, 403]) {
        const app = harness({token: 'expired', status}); await flush();
        assert.equal(app.nodes['user-menu'].hidden, true);
        assert.equal(app.nodes['buyer-login'].textContent, '请登录');
        assert.match(app.nodes['buyer-auth-status'].textContent, /登录|账号/);
        assert.equal(app.cleared(), true);
    }
});
test('network failure does not erase credentials or pretend validation succeeded', async () => {
    const app = harness({token: 'synthetic-token', fail: true}); await flush();
    assert.equal(app.nodes['user-menu'].hidden, true);
    assert.equal(app.cleared(), false);
    assert.equal(app.nodes['buyer-auth-retry'].hidden, false);
});
test('merchant browsing public products keeps its identity and workspace link', async () => {
    const app = harness({token: 'merchant-token', redirect: '/merchant_dashboard.html'}); await flush();
    assert.equal(app.nodes['user-menu'].hidden, true);
    assert.equal(app.nodes['buyer-login'].href, '/merchant_dashboard.html');
    assert.equal(app.nodes['buyer-login'].textContent, '返回工作台');
    assert.equal(app.cleared(), false);
});
test('a late response cannot restore an account after this tab changed identity', async () => {
    const app = harness({token: 'first'}); app.setToken(null); await flush();
    assert.equal(app.nodes['user-menu'].hidden, true);
    assert.equal(app.nodes['buyer-login'].textContent, '请登录');
});
test('login labels follow the shared header language without changing the destination', async () => {
    const options = {lang: 'en'};
    const app = harness(options); await flush();
    assert.equal(app.nodes['buyer-login'].textContent, 'Sign in');
    options.lang = 'ar'; app.events['buyer:language-change']();
    assert.equal(app.nodes['buyer-login'].textContent, 'تسجيل الدخول');
    assert.equal(app.nodes['buyer-login'].href, '/login.html');
});
test('retry can recover from an unavailable session without clearing the token', async () => {
    const options = {token: 'synthetic-token', fail: true};
    const app = harness(options); await flush(); options.fail = false;
    await app.nodes['buyer-auth-retry'].listeners.click();
    assert.equal(app.nodes['user-menu'].hidden, false);
    assert.equal(app.cleared(), false);
});
test('unexpected server destinations are not exposed as account links', async () => {
    const app = harness({token: 'synthetic-token', redirect: 'https://example.invalid'}); await flush();
    assert.equal(app.nodes['user-menu'].hidden, true);
    assert.equal(app.nodes['buyer-login'].href, '/login.html');
    assert.equal(app.nodes['buyer-auth-retry'].hidden, false);
});
