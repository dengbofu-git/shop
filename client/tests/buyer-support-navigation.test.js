const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../static/js/buyer-support.js'), 'utf8');
const streamSource = fs.readFileSync(require.resolve('../static/js/buyer-support-stream.js'), 'utf8');
const contract = 'focused-query-v1';
class Node {
    constructor(tag = 'div') { this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {}; this.events = {}; this.style = {}; this.value = ''; this.hidden = false; this._text = ''; this.innerHTML = ''; }
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
    set textContent(value) { this._text = value; this.children = []; }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
    setAttribute(key, value) { this.attrs[key] = value; }
    removeAttribute(key) { delete this.attrs[key]; }
    addEventListener(key, handler) { this.events[key] = handler; }
    remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(child => child !== this); }
    focus() {}
    querySelectorAll(selector) { return descendants(this).filter(node => selector.startsWith('.') ? (node.className || '').split(' ').includes(selector.slice(1)) : node.tag === selector); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    contains(node) { return descendants(this).includes(node); }
}
function descendants(node) { return node.children.flatMap(child => [child, ...descendants(child)]); }
function store(entries = []) {
    const data = new Map(entries);
    return {data, get length() { return data.size; }, key: i => [...data.keys()][i], getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key)};
}
const ok = value => ({ok: true, status: 200, json: async () => value});
const tick = () => new Promise(resolve => setImmediate(resolve));
async function page({local = [], session = [], reply, fetcher} = {}) {
    const nodes = new Map(), events = {}, calls = [], chatCalls = [];
    const get = id => { if (!nodes.has(id)) { const node = new Node(); node.id = id; nodes.set(id, node); } return nodes.get(id); };
    get('bs-history-older').parentNode = new Node();
    get('bs-history').hidden = true;
    get('currency-select').value = 'CNY';
    const context = {console, URL, Set, Map, Uint8Array, AbortController, Event, sessionStorage: store(session), localStorage: store(local),
        document: {getElementById: get, createElement: tag => new Node(tag), createTextNode: value => { const node = new Node(); node.textContent = value; return node; }, createDocumentFragment: () => new Node('fragment'), querySelectorAll: () => [], addEventListener() {}},
        AuthStorage: {getUser: () => 'buyer', getToken: () => 'synthetic'}, TeaMoney: {format: value => value},
        location: {origin: 'https://example.invalid', reload() { context.reloads++; }}, reloads: 0,
        crypto: {getRandomValues: data => data.fill(1)}, addEventListener: (name, fn) => { events[name] = fn; },
        fetch: async (url, options) => { calls.push({url, options}); return fetcher ? fetcher(url, options) : ok({preferences: {}, conversations: [], next_cursor: null}); },
        SupportStream: {chat: async (data, options) => { chatCalls.push({data: {...data}, options}); if (reply) return reply(data, options); return {answer: '完成', conversation_id: 'new-id', revision: 1}; }}};
    context.window = context;
    vm.createContext(context);
    // Inspect closure state without replacing production behavior.
    vm.runInContext(source.replace(/\}\)\(\);\s*$/, 'window.supportState = () => ({pending, selectedBundle, drafts, cartOperations, conversation, restoreBlocked}); window.renderResult = showResult; window.saveSupportDraft = saveDraft; })();'), context);
    await tick(); await tick();
    return {context, get, events, calls, chatCalls, async submit(text) { get('bs-input').value = text; await get('bs-form').events.submit({preventDefault() {}}); }};
}
async function stream(fetcher) {
    const context = {module: {exports: {}}, fetch: fetcher, TextDecoder};
    vm.runInNewContext(streamSource, context);
    return context.module.exports;
}
function streamOptions() { return {token: 'synthetic', checkIdentity() {}, onStatus() {}, onAnswer() {}}; }
function bundleResult() {
    return {answer: '推荐方案', conversation_id: 'new-id', revision: 1, intent: 'recommendation', request_id: '11111111-1111-4111-8111-111111111111', recommendation_bundles: [
        {bundle_id: 'bundle-aaaaaaaaaaaa', currency: 'CNY', subtotal: '10.00', items: [{sku_id: 1, name: '红茶', currency: 'CNY', quantity: 1, price: '10.00', line_subtotal: '10.00'}]}
    ]};
}

test('both fixed navigation links survive bundle early return and history rendering', async () => {
    const app = await page();
    const bubble = new Node(), parent = new Node(); parent.appendChild(bubble);
    app.context.renderResult(bubble, {...bundleResult(), actions: [{type: 'navigate', target: 'buyer_products'}, {type: 'navigate', target: 'buyer_orders'}]}, '2026-11-05');
    const links = descendants(parent).filter(node => node.className === 'bs-navigation-link');
    assert.deepEqual(links.map(node => node.href), ['/buyer_products.html', '/buyer_orders.html']);
    assert.deepEqual(links.map(node => node.textContent), ['进入商品采购', '进入订单中心']);
    assert(links.every(node => !Object.hasOwn(node.events, 'click') && !node.target));
    assert.equal(app.chatCalls.length, 0);
});
test('ordinary recommendations retain the shared entry and duplicate targets render once', async () => {
    const app = await page(); const bubble = new Node(), parent = new Node(); parent.appendChild(bubble);
    app.context.renderResult(bubble, {answer: '推荐', actions: [{type: 'navigate', target: 'buyer_products'}, {type: 'navigate', target: 'buyer_products'}], recommendations: [{sku_id: 7, name: '红茶', price: '10.00', currency: 'CNY'}]});
    assert.deepEqual(descendants(parent).filter(n => n.className === 'bs-navigation-link').map(n => n.href), ['/buyer_products.html']);
    assert(descendants(parent).some(n => n.className === 'bs-product'));
});
test('blocked, unknown, extra URL fields and oversized actions cannot create links', async () => {
    const app = await page();
    for (const result of [
        {compliance_blocked: true, actions: [{type: 'navigate', target: 'buyer_orders'}]},
        {actions: [{type: 'navigate', target: 'buyer_orders', url: 'https://evil.invalid'}]},
        {actions: [{type: 'navigate', target: 'buyer_orders', href: '/cart.html'}]},
        {actions: [{type: 'navigate', target: 'https://evil.invalid'}]},
        {actions: [{type: 'navigate', target: ['buyer_orders']}]},
        {actions: Array(3).fill({type: 'navigate', target: 'buyer_orders'})}
    ]) { const bubble = new Node(), parent = new Node(); parent.appendChild(bubble); app.context.renderResult(bubble, {answer: '回复', ...result}); assert.equal(descendants(parent).filter(n => n.tag === 'a').length, 0); }
});
test('single-order links retain the strict anonymous local source', async () => {
    const app = await page(); const bubble = new Node(), parent = new Node(); parent.appendChild(bubble);
    const detail = '/buyer_orders.html#support-order=os-' + 'a'.repeat(64);
    app.context.renderResult(bubble, {answer: '状态', order_result: {orders: [{reference: '第一笔', detail_url: detail}, {reference: '外部', detail_url: 'https://evil.invalid'}]}});
    assert.deepEqual(descendants(parent).filter(n => n.tag === 'a').map(n => n.href), [detail]);
});
test('startup removes only legacy assistant keys and preserves the focused namespace on return', async () => {
    const conversationKey = 'support-focused-query-v1:conversation:buyer';
    const saved = JSON.stringify({conversation_id: 'saved', revision: 2});
    const app = await page({session: [['support-conversation:buyer', 'old'], [conversationKey, saved], ['token', 'login'], ['cart', 'goods']],
        local: [['support-hidden-history:buyer', '["old"]'], ['support-focused-query-v1:hidden-history:buyer', '["hidden"]'], ['currency', 'CNY'], ['preferences', 'tea']],
        fetcher: async url => url.includes('/conversations/saved/') ? ok({conversation_id: 'saved', revision: 2, title: '咨询', turns: [], next_before_sequence: null}) : ok({preferences: {}, conversations: []})});
    assert.equal(app.context.sessionStorage.getItem('support-conversation:buyer'), null);
    assert.equal(app.context.localStorage.getItem('support-hidden-history:buyer'), null);
    assert.equal(app.context.sessionStorage.getItem('token'), 'login');
    assert.equal(app.context.sessionStorage.getItem('cart'), 'goods');
    assert.equal(app.context.localStorage.getItem('preferences'), 'tea');
    assert.equal(app.context.localStorage.getItem('currency'), 'CNY');
    assert.equal(app.context.sessionStorage.getItem(conversationKey), saved);
    app.get('bs-input').value = '未发送草稿';
    await app.events.pageshow({persisted: true});
    assert.equal(app.get('bs-input').value, '未发送草稿');
    assert.equal(app.context.supportState().conversation.conversation_id, 'saved');
    assert.equal(app.context.localStorage.getItem('support-focused-query-v1:hidden-history:buyer'), '["hidden"]');
    assert(app.calls.filter(c => c.url.includes('/conversations/')).every(c => c.options.headers['X-Support-Contract'] === contract));
    assert(app.calls.filter(c => c.url.includes('/preferences/')).every(c => !c.options.headers['X-Support-Contract']));
});
test('contract rejection clears pending assistant state, blocks resubmission and requires a page refresh', async () => {
    const error = Object.assign(Error('请刷新'), {status: 409, errorCode: 'SUPPORT_CONTRACT_CHANGED', retryable: false});
    let request = 0;
    const app = await page({reply: async () => { if (++request === 1) return bundleResult(); throw error; }});
    await app.submit('推荐方案');
    app.get('bs-input').value = '方案草稿'; app.context.saveSupportDraft();
    const tab = descendants(app.get('bs-messages')).find(n => n.attrs['aria-pressed']); tab.events.click();
    app.context.supportState().cartOperations.example = {request_id: 'old-operation'};
    assert(app.context.supportState().selectedBundle);
    assert.equal(Object.keys(app.context.supportState().drafts).length, 1);
    await app.submit('旧问题');
    assert.equal(app.context.supportState().pending, null);
    assert.equal(app.context.supportState().selectedBundle, null);
    assert.equal(Object.keys(app.context.supportState().drafts).length, 0);
    assert.equal(Object.keys(app.context.supportState().cartOperations).length, 0);
    assert.equal(app.get('bs-input').value, '');
    assert.equal(app.get('bs-send').disabled, true);
    assert.equal(app.get('bs-new-conversation').disabled, true);
    assert.match(app.get('bs-conversation-status').textContent, /刷新/);
    assert(app.get('bs-messages').querySelectorAll('a').some(a => a.textContent.includes('刷新')));
    await app.submit('新问题'); assert.equal(app.chatCalls.length, 2);
    assert.equal(app.calls.filter(c => c.url.includes('/conversations/')).length, 0);
});
test('BFCache contract mismatch invalidates the in-memory draft without replaying or restoring a session', async () => {
    const app = await page({fetcher: async url => url.includes('/conversations/') ? {ok: false, status: 409, json: async () => ({error_code: 'SUPPORT_CONTRACT_CHANGED', error: '请刷新', retryable: false})} : ok({preferences: {}})});
    app.get('bs-input').value = '旧草稿';
    await app.events.pageshow({persisted: true});
    assert.equal(app.get('bs-input').value, ''); assert.equal(app.get('bs-send').disabled, true);
    assert.equal(app.chatCalls.length, 0); assert.equal(app.context.supportState().conversation, null);
});
test('deleted saved conversations require refresh instead of silently opening a replacement', async () => {
    const app = await page({session: [['support-focused-query-v1:conversation:buyer', JSON.stringify({conversation_id: 'deleted', revision: 2})]],
        fetcher: async url => url.includes('/conversations/') ? {ok: false, status: 404, json: async () => ({error: '咨询不存在'})} : ok({preferences: {}})});
    assert.equal(app.get('bs-send').disabled, true); assert.match(app.get('bs-conversation-status').textContent, /刷新/);
    await app.submit('继续'); assert.equal(app.chatCalls.length, 0);
});
test('ordinary order-not-queryable 404 keeps the draft available for a corrected question', async () => {
    const app = await page({reply: async () => { throw Object.assign(Error('未找到可查询的订单'), {status: 404, errorCode: 'ORDER_NOT_QUERYABLE'}); }});
    await app.submit('查我的订单');
    assert.equal(app.get('bs-input').value, '查我的订单');
    assert.equal(app.get('bs-send').disabled, false);
    assert.equal(app.context.supportState().restoreBlocked, false);
    assert.equal(app.context.supportState().pending, null);
});
test('ordinary revision conflicts retain the existing explicit resend flow', async () => {
    const app = await page({reply: async () => { throw Object.assign(Error('会话已更新'), {status: 409, errorCode: 'CONVERSATION_CONFLICT'}); }});
    await app.submit('继续咨询');
    assert.equal(app.get('bs-send').disabled, false);
    assert.equal(app.get('bs-input').value, '继续咨询');
    assert.match(app.get('bs-messages').textContent, /请重新发送问题/);
    assert.equal(app.chatCalls.length, 1);
});
test('a chat response naming a missing conversation requires refresh without starting another chat', async () => {
    const app = await page({reply: async () => { throw Object.assign(Error('会话已删除'), {status: 404, errorCode: 'CONVERSATION_NOT_FOUND'}); }});
    await app.submit('旧会话问题');
    assert.equal(app.get('bs-send').disabled, true);
    assert.equal(app.get('bs-input').value, '');
    assert.equal(app.chatCalls.length, 1);
});
test('SSE requests send the new contract and preserve normal JSON error parsing', async () => {
    let options;
    const api = await stream(async (url, value) => { options = value; return {ok: false, status: 503, headers: {get: () => 'application/json'}, json: async () => ({error: '稍后再试', error_code: 'MEMORY_STORAGE_UNAVAILABLE'})}; });
    await assert.rejects(api.chat({message: '咨询'}, streamOptions()), error => error.status === 503 && error.errorCode === 'MEMORY_STORAGE_UNAVAILABLE' && error.message === '稍后再试');
    assert.equal(options.headers['X-Support-Contract'], contract);
});
test('JSON and SSE contract failures retain retryable false without a second request', async () => {
    for (const sse of [false, true]) {
        let calls = 0;
        const api = await stream(async () => { calls++; const error = {error_code: 'SUPPORT_CONTRACT_CHANGED', status: 409, error: '请刷新页面', retryable: false};
            if (!sse) return {ok: false, status: 409, headers: {get: () => 'application/json'}, json: async () => error};
            return {ok: true, headers: {get: () => 'text/event-stream'}, body: {getReader: () => ({read: async () => ({value: new TextEncoder().encode('event: error\ndata: ' + JSON.stringify(error) + '\n\n'), done: false}), cancel: async () => {}, releaseLock() {}})}};
        });
        await assert.rejects(api.chat({message: '咨询'}, streamOptions()), error => error.status === 409 && error.errorCode === 'SUPPORT_CONTRACT_CHANGED' && error.retryable === false);
        assert.equal(calls, 1);
    }
});
test('successful JSON and SSE retain the same committed navigation payload', async () => {
    const result = {answer: '进入订单中心', conversation_id: 'saved', revision: 1, actions: [{type: 'navigate', target: 'buyer_orders'}]};
    for (const sse of [false, true]) {
        let cancelled = false;
        const api = await stream(async () => sse
            ? {ok: true, headers: {get: () => 'text/event-stream'}, body: {getReader: () => ({read: async () => ({value: new TextEncoder().encode('event: done\ndata: ' + JSON.stringify(result) + '\n\n'), done: false}), cancel: async () => { cancelled = true; }, releaseLock() {}})}}
            : {ok: true, headers: {get: () => 'application/json'}, json: async () => result});
        const received = await api.chat({message: '订单中心'}, streamOptions());
        assert.equal(JSON.stringify(received), JSON.stringify(result));
        assert.equal(cancelled, sse);
    }
});


function orderReply(revision) {
    return {answer: '近期订单', revision, order_display_boundary: 'replace', order_result: {status: 'success', orders: [1, 2, 3].map(n => ({
        reference: '近期订单' + n, created_date: '2026-11-04', order_status: '待发货', payment_status: 'paid', shipping_status: 'not_shipped',
        detail_url: '/buyer_orders.html#support-order=os-' + String.fromCharCode(96 + n).repeat(64)
    }))}};
}
function renderOrders(app, reply) {
    const parent = new Node(), bubble = parent.appendChild(new Node());
    app.context.renderResult(bubble, reply);
    return descendants(parent);
}
test('order previews open without querying and selection preserves the draft until the next turn', async () => {
    const app = await page();
    const nodes = renderOrders(app, orderReply(4));
    const card = nodes.filter(n => n.className === 'bs-order-preview')[1];
    card.events.mouseenter();
    assert.equal(card.open, true);
    assert.deepEqual(descendants(card).filter(n => n.tag === 'dt').map(n => n.textContent), ['付款状态', '发货状态']);
    assert.deepEqual(descendants(card).filter(n => n.tag === 'dd').map(n => n.textContent), ['已付款', '尚未发货']);
    app.get('bs-input').value = '发货了吗？';
    const choose = nodes.filter(n => n.className === 'bs-order-choose')[1];
    choose.events.click();
    assert.equal(app.get('bs-input').value, '发货了吗？');
    assert.equal(app.chatCalls.length, 0);
    assert(app.get('bs-order-selection').textContent.includes('近期订单2'));
    await app.submit(app.get('bs-input').value);
    assert.equal(app.chatCalls[0].data.message, '针对当前展示的第2笔订单，发货了吗？');
    assert.equal(app.get('bs-order-selection').hidden, true);
});
test('new order boundaries disable old selectors and older history cannot take over selection', async () => {
    const app = await page();
    const old = renderOrders(app, orderReply(4)).filter(n => n.className === 'bs-order-choose');
    renderOrders(app, {answer: '失效', revision: 5, order_display_boundary: 'invalidate'});
    assert(old.every(n => n.disabled));
    const current = renderOrders(app, orderReply(7)).filter(n => n.className === 'bs-order-choose');
    const history = renderOrders(app, orderReply(2)).filter(n => n.className === 'bs-order-choose');
    assert(history.every(n => n.disabled));
    assert(current.every(n => !n.disabled));
    old[1].events.click();
    assert.equal(app.get('bs-order-selection').hidden, true);
    current[0].events.click();
    assert(app.get('bs-order-selection').textContent.includes('近期订单1'));
});
test('cancelling and starting a new consultation clear the selected order without sending', async () => {
    const app = await page();
    const nodes = renderOrders(app, orderReply(4));
    const choose = nodes.find(n => n.className === 'bs-order-choose');
    choose.events.click();
    descendants(app.get('bs-order-selection')).find(n => n.tag === 'button').events.click();
    assert.equal(app.get('bs-order-selection').hidden, true);
    choose.events.click();
    app.get('bs-new-conversation').events.click();
    assert.equal(app.get('bs-order-selection').hidden, true);
    assert(choose.disabled);
    assert.equal(app.chatCalls.length, 0);
});

test('clicking a hover-opened order keeps its preview available on the first click', async () => {
    const app = await page();
    const nodes = renderOrders(app, orderReply(4));
    const card = nodes.find(n => n.className === 'bs-order-preview');
    const summary = card.children[0];
    card.events.mouseenter();
    let prevented = 0;
    summary.events.click({preventDefault() { prevented++; }});
    assert.equal(prevented, 1);
    assert.equal(card.open, true);
    summary.events.click({preventDefault() { prevented++; }});
    assert.equal(prevented, 1);
});

test('recent orders replace duplicated text with one group while keeping the scope and order center', async () => {
    const app = await page();
    const result = orderReply(4);
    result.actions = [{type: 'navigate', target: 'buyer_orders'}];
    result.order_result.orders[0].order_status = '已关闭';
    result.order_result.query = {topic: 'order_status', filters: {created_date: {start: '2026-11-01', end: '2026-11-25'}}};
    result.answer = [
        '创建日期：2026-11-01 至 2026-11-25（北京时间，含首尾日期）。',
        '近期订单1（2026-11-04）：已关闭。',
        '近期订单2（2026-11-04）：待发货。',
        '近期订单3（2026-11-04）：待发货。',
        '以上展示该范围内最近的3笔订单；完整浏览请进入订单中心。',
        '订单状态以订单详情为准。'
    ].join('\n');
    const nodes = renderOrders(app, result);
    assert.equal(nodes[0].hidden, true);
    const group = nodes.find(n => n.className === 'bs-order-group');
    const within = descendants(group);
    assert.deepEqual(within.filter(n => n.tag === 'time').map(n => n.dateTime), Array(3).fill('2026-11-04'));
    assert.deepEqual(within.filter(n => n.className === 'bs-order-status').map(n => n.dataset.tone), ['neutral', 'waiting', 'waiting']);
    assert.equal(group.children[0].children[1].href, '/buyer_orders.html');
    assert.equal(nodes.filter(n => n.href === '/buyer_orders.html').length, 1);
    assert(group.textContent.includes('创建日期：2026-11-01 至 2026-11-25'));
});

test('order compaction preserves the queried status, payment caveat and other task text', async () => {
    const app = await page();
    const result = orderReply(4);
    result.order_result.orders = result.order_result.orders.slice(0, 1);
    result.order_result.query = {topic: 'payment_status'};
    result.answer = [
        '另一个问题的回复。',
        ['近期订单1（2026-11-04）：待发货；付款状态：已付款。',
            '付款状态依据订单业务状态解释，不代表独立的支付到账核验。', '订单状态以订单详情为准。'].join('\n')
    ].join('\n\n');
    const nodes = renderOrders(app, result);
    assert.equal(nodes[0].hidden, false);
    assert.equal(nodes[0].textContent, '另一个问题的回复。');
    assert.equal(nodes.find(n => n.className === 'bs-order-requested').textContent, '付款状态：已付款');
    assert(nodes.find(n => n.className === 'bs-order-notes').textContent.includes('不代表独立的支付到账核验'));
    result.order_result.orders[0].detail_url = '';
    const fallback = renderOrders(app, result);
    assert.equal(fallback[0].textContent, result.answer);
    assert.equal(fallback.some(n => n.className === 'bs-order-group'), false);
});
