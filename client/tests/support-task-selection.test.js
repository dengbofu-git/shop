const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require.resolve('../static/js/buyer-support.js'), 'utf8');
const streamSource = fs.readFileSync(require.resolve('../static/js/buyer-support-stream.js'), 'utf8');
const contract = 'recommendation-tasks-v1';
const taskA = {id: '11111111-1111-4111-8111-111111111111', title: '红茶推荐', revision: 2, status: 'pending'};
const taskB = {id: '22222222-2222-4222-8222-222222222222', title: '白茶推荐', revision: 1, status: 'completed'};
class Node {
    constructor(tag = 'div') {
        this.tag = tag; this.children = []; this.dataset = {}; this.events = {}; this.attrs = {};
        this.style = {}; this.hidden = false; this.value = ''; this.innerHTML = ''; this._text = '';
    }
    appendChild(node) { node.parentNode = this; this.children.push(node); return node; }
    insertBefore(node, next) { node.parentNode = this; this.children.splice(this.children.indexOf(next), 0, node); }
    set textContent(value) { this._text = value; this.children = []; }
    get textContent() { return this._text + this.children.map(node => node.textContent).join(''); }
    setAttribute(name, value) { this.attrs[name] = value; }
    removeAttribute(name) { delete this.attrs[name]; }
    addEventListener(name, callback) { this.events[name] = callback; }
    querySelectorAll(selector) { return descendants(this).filter(node => selector.startsWith('.') ?
        (node.className || '').split(' ').includes(selector.slice(1)) : node.tag === selector); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    contains(node) { return node === this || descendants(this).includes(node); }
    remove() { if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(node => node !== this); }
    focus() { this.focused = true; }
}
function descendants(node) { return node.children.flatMap(child => [child, ...descendants(child)]); }
function storage(entries = []) {
    const data = new Map(entries);
    return {get length() { return data.size; }, key: i => [...data.keys()][i],
        getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key)};
}
const tick = () => new Promise(resolve => setImmediate(resolve));
const ok = result => ({ok: true, status: 200, json: async () => result});
function detail(active = taskB, directory = [taskA, taskB]) {
    return {conversation_id: 'saved', revision: 4, title: '茶叶采购', turns: [], next_before_sequence: null,
        task_summary: active, task_directory: directory, task_directory_truncated: false};
}
async function page({reply, latest = detail(), saved = true, restoreError = null} = {}) {
    const nodes = new Map(), calls = [], chats = [], documentEvents = {}, windowEvents = {};
    let token = 'synthetic';
    const get = id => { if (!nodes.has(id)) nodes.set(id, Object.assign(new Node(), {id})); return nodes.get(id); };
    get('bs-task-switcher').appendChild(get('bs-task-toggle'));
    get('bs-task-switcher').appendChild(get('bs-task-options'));
    get('bs-history-older').parentNode = new Node();
    get('bs-history').hidden = true;
    const reference = JSON.stringify({conversation_id: 'saved', revision: 4});
    const context = {console, URL, Set, Uint8Array, AbortController, Event,
        document: {getElementById: get, createElement: tag => new Node(tag), createDocumentFragment: () => new Node('fragment'),
            createTextNode: text => Object.assign(new Node(), {_text: text}), querySelectorAll: () => [],
            addEventListener(name, callback) { documentEvents[name] = callback; }},
        AuthStorage: {getToken: () => token, getUser: () => 'buyer'},
        localStorage: storage(), sessionStorage: storage(saved ? [['support-' + contract + ':conversation:buyer', reference]] : []),
        crypto: {getRandomValues: bytes => bytes.fill(1)}, addEventListener(name, callback) { windowEvents[name] = callback; },
        fetch: async (url, options) => {
            calls.push({url, options});
            if (!url.includes('/preferences/') && restoreError) throw restoreError;
            if (url.includes('/conversations/?')) return ok({conversations: [], next_cursor: null});
            return ok(url.includes('/preferences/') ? {preferences: {}, support_contract: contract} : latest);
        },
        SupportStream: {chat: async (body, options) => { chats.push({body: {...body}, options}); return reply(body, options); }}};
    context.window = context;
    vm.createContext(context);
    vm.runInContext(source.replace(/\}\)\(\);\s*$/,
        'window.inspectTasks = () => ({taskSummary, taskDirectory, pending, conversation}); window.renderResult = showResult; })();'), context);
    await tick(); await tick();
    return {context, get, calls, chats, panel: get('bs-task-options'), toggle: get('bs-task-toggle'),
        documentEvents, windowEvents, setToken(value) { token = value; }};
}
function taskButton(app, title) {
    return app.panel.querySelectorAll('button').find(button => button.textContent === title);
}
function openPicker(app) { app.toggle.events.click(); }
test('task contract initializes before restoring a collapsed header picker', async () => {
    const app = await page();
    assert.equal(app.calls[0].url, '/v1/support/preferences/');
    assert.equal(app.calls[1].options.headers['X-Support-Contract'], contract);
    assert.equal(app.toggle.hidden, false);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.toggle.attrs['aria-expanded'], 'false');
    assert.doesNotMatch(app.panel.textContent, /当前推荐：/);
    openPicker(app);
    assert.equal(app.panel.hidden, false);
    assert.equal(app.toggle.attrs['aria-expanded'], 'true');
    const buttons = app.panel.querySelectorAll('button');
    assert.equal(buttons.find(button => button.textContent === '白茶推荐').disabled, true);
    assert.equal(buttons.find(button => button.textContent === '白茶推荐').attrs['aria-pressed'], 'true');
    assert.equal(app.get('bs-quick-prompts').hidden, true);
    assert.equal(app.chats.length, 0);
});
test('selection is a versioned request and changes the current task only after commit', async () => {
    let finish;
    const app = await page({reply: async (body, options) => {
        options.onAnswer('正在切换');
        return new Promise(resolve => { finish = resolve; });
    }});
    app.get('bs-input').value = '还没发送的预算问题';
    openPicker(app);
    const red = taskButton(app, '红茶推荐');
    const pending = red.events.click();
    await tick();
    assert.equal(app.context.inspectTasks().taskSummary.id, taskB.id);
    assert.deepEqual(JSON.parse(JSON.stringify(app.chats[0].body.task_selection)), {task_id: taskA.id, expected_revision: 2});
    assert.equal(app.chats[0].body.expected_revision, 4);
    assert.equal(app.chats[0].body.conversation_id, 'saved');
    assert.equal(app.chats[0].options.contract, contract);
    assert.equal(app.chats[0].body.bundle_selection, undefined);
    assert.equal(app.panel.hidden, true);
    finish({...detail(taskA), answer: '已切换到红茶推荐', request_id: 'new', revision: 5});
    await pending;
    assert.equal(app.context.inspectTasks().taskSummary.id, taskA.id);
    assert.equal(app.get('bs-input').value, '还没发送的预算问题');
    assert.equal(app.chats.length, 1);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.toggle.attrs['aria-expanded'], 'false');
    assert.equal(app.toggle.focused, true);
    openPicker(app);
    assert.equal(taskButton(app, '红茶推荐').attrs['aria-pressed'], 'true');
});
test('historical message rendering cannot replace the authoritative current task', async () => {
    const app = await page();
    const bubble = new Node(), row = new Node(); row.appendChild(bubble);
    app.context.renderResult(bubble, {...detail(taskA), answer: '旧的红茶方案'}, '2026-11-10');
    assert.equal(app.context.inspectTasks().taskSummary.id, taskB.id);
    assert.equal(app.panel.hidden, true);
    openPicker(app);
    assert.equal(taskButton(app, '白茶推荐').attrs['aria-pressed'], 'true');
    assert.equal(app.chats.length, 0);
});
test('a task conflict restores current state without resubmitting the selection', async () => {
    const app = await page({reply: async () => { throw Object.assign(Error('任务已更新'), {status: 409}); }});
    app.get('bs-input').value = '不要丢失的草稿';
    openPicker(app);
    await taskButton(app, '红茶推荐').events.click();
    assert.equal(app.chats.length, 1);
    assert.equal(app.context.inspectTasks().pending, null);
    assert.equal(app.context.inspectTasks().taskSummary.id, taskB.id);
    assert.match(app.get('bs-messages').textContent, /重新发送/);
    assert.equal(app.get('bs-input').value, '不要丢失的草稿');
    assert.equal(app.panel.hidden, true);
    openPicker(app);
    assert.equal(taskButton(app, '白茶推荐').attrs['aria-pressed'], 'true');
});
test('invalid and expired directory entries cannot create task-selection requests', async () => {
    const invalid = {...taskA, id: 'forged'};
    const expired = {...taskA, status: 'expired'};
    const app = await page({latest: detail(taskB, [invalid, expired, taskB])});
    assert.equal(app.toggle.hidden, true);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.panel.querySelectorAll('button').length, 0);
    assert.equal(app.chats.length, 0);
});
test('zero or one resumable recommendation never exposes a picker', async () => {
    for (const latest of [detail(null, []), detail(taskA, [taskA]),
        detail(null, [{...taskA, status: 'cancelled'}, {...taskB, status: 'expired'}])]) {
        const app = await page({latest});
        assert.equal(app.toggle.hidden, true);
        assert.equal(app.panel.hidden, true);
        openPicker(app);
        assert.equal(app.panel.hidden, true);
        assert.equal(app.chats.length, 0);
    }
});
test('cancelled and expired choices stay out of a multi-recommendation picker', async () => {
    const cancelled = {...taskA, id: '33333333-3333-4333-8333-333333333333', title: '已取消红茶', status: 'cancelled'};
    const expired = {...taskB, id: '44444444-4444-4444-8444-444444444444', title: '已过期白茶', status: 'expired'};
    const app = await page({latest: detail(taskB, [taskA, cancelled, expired, taskB])});
    openPicker(app);
    assert.deepEqual(app.panel.querySelectorAll('button').map(button => button.textContent), ['红茶推荐', '白茶推荐']);
    assert.equal(app.chats.length, 0);
});
test('restoring a cancelled consultation does not revive its historical recommendation', async () => {
    const cancelled = {...taskA, status: 'cancelled'};
    const latest = {...detail(null, [cancelled]), turns: [{message: '之前推荐的红茶', created_at: '2026-11-10',
        response: {...detail(taskA), answer: '旧红茶方案', intent: 'recommendation'}}]};
    const app = await page({latest});
    assert.equal(app.context.inspectTasks().taskSummary, null);
    assert.equal(app.context.inspectTasks().taskDirectory[0].status, 'cancelled');
    assert.equal(app.toggle.hidden, true);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.get('bs-quick-prompts').hidden, true);
    assert.equal(app.chats.length, 0);
});
test('escape, outside pointer and repeated toggle close the picker without sending a turn', async () => {
    const app = await page();
    openPicker(app);
    let prevented = false;
    app.get('bs-task-switcher').events.keydown({key: 'Escape', preventDefault() { prevented = true; }});
    assert(prevented);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.toggle.focused, true);
    openPicker(app);
    app.documentEvents.pointerdown({target: app.toggle});
    assert.equal(app.panel.hidden, false);
    app.documentEvents.pointerdown({target: app.get('bs-input')});
    assert.equal(app.panel.hidden, true);
    openPicker(app); openPicker(app);
    assert.equal(app.panel.hidden, true);
    openPicker(app);
    app.get('bs-history-toggle').events.click();
    await tick(); await tick();
    assert.equal(app.panel.hidden, true);
    assert.equal(app.get('bs-history').hidden, false);
    assert.equal(app.chats.length, 0);
});
test('new consultation resets task choices and shows only the empty-conversation shortcuts', async () => {
    const app = await page();
    openPicker(app);
    app.get('bs-new-conversation').events.click();
    assert.equal(app.context.inspectTasks().conversation, null);
    assert.equal(app.toggle.hidden, true);
    assert.equal(app.panel.hidden, true);
    assert.equal(app.get('bs-quick-prompts').hidden, false);
    assert.equal(app.chats.length, 0);
});
test('shortcuts remain hidden after an unsuccessful first question until a new consultation', async () => {
    let fail;
    const app = await page({saved: false, reply: async () => new Promise((resolve, reject) => { fail = reject; })});
    assert.equal(app.get('bs-quick-prompts').hidden, false);
    app.get('bs-input').value = '推荐一些红茶';
    const submitted = app.get('bs-form').events.submit({preventDefault() {}});
    await tick();
    assert.equal(app.get('bs-quick-prompts').hidden, true);
    fail(Object.assign(Error('服务暂不可用'), {status: 503}));
    await submitted;
    assert.equal(app.context.inspectTasks().conversation, null);
    assert.equal(app.get('bs-quick-prompts').hidden, true);
    assert.equal(app.get('bs-input').value, '推荐一些红茶');
    app.get('bs-new-conversation').events.click();
    assert.equal(app.get('bs-quick-prompts').hidden, false);
});
test('blocked history restoration and identity changes do not expose fresh-question shortcuts', async () => {
    const blocked = await page({restoreError: Error('网络断开')});
    assert.equal(blocked.get('bs-quick-prompts').hidden, true);
    blocked.get('bs-new-conversation').events.click();
    assert.equal(blocked.get('bs-quick-prompts').hidden, false);
    const app = await page({saved: false});
    app.setToken('another-account');
    app.windowEvents.storage();
    assert.equal(app.get('bs-quick-prompts').hidden, true);
    assert.equal(app.toggle.hidden, true);
    assert.equal(app.chats.length, 0);
});
test('SSE sends the initialized task contract instead of its compatibility default', async () => {
    const calls = [];
    const context = {module: {exports: {}}, TextDecoder, fetch: async (url, options) => {
        calls.push({url, options});
        return {ok: true, status: 200, headers: {get: () => 'application/json'}, json: async () => ({answer: '已保存'})};
    }};
    vm.runInNewContext(streamSource, context);
    await context.module.exports.chat({message: '切换推荐任务'}, {
        contract, token: 'synthetic', checkIdentity() {}, onStatus() {}, onAnswer() {}
    });
    assert.equal(calls[0].options.headers['X-Support-Contract'], contract);
});
