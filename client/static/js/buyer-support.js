(function () {
    'use strict';
    var form = document.getElementById('bs-form');
    var input = document.getElementById('bs-input');
    var send = document.getElementById('bs-send');
    var messages = document.getElementById('bs-messages');
    var newConversation = document.getElementById('bs-new-conversation');
    var preferenceForm = document.getElementById('bs-preferences-form');
    var preferenceStatus = document.getElementById('bs-preference-status');
    var preferenceFields = {
        categories: document.getElementById('bs-pref-categories'),
        brands: document.getElementById('bs-pref-brands'),
        keywords: document.getElementById('bs-pref-keywords'),
        disliked_categories: document.getElementById('bs-pref-disliked-categories'),
        disliked_brands: document.getElementById('bs-pref-disliked-brands'),
        disliked_keywords: document.getElementById('bs-pref-disliked-keywords')
    };
    var labels = { recommendation: '商品推荐', recommendation_explanation: '推荐理由', question_answering: '咨询问答', product_details: '商品详情', after_sales: '售后服务', navigation: '页面入口', clarification: '补充信息', multi_intent: '多任务', unavailable: '其他问题' };
    var supportContract = 'focused-query-v1';
    var storagePrefix = 'support-' + supportContract + ':';
    var storageKey = storagePrefix + 'conversation:' + (AuthStorage.getUser() || '');
    var conversation = null;
    var pending = null;
    var selectedBundle = null;
    var orderDisplayRevision = 0;
    var orderChoiceButtons = [];
    var selectedOrder = null;
    var orderSelection = document.getElementById('bs-order-selection');
    orderSelection.hidden = true;
    var taskSummary = null;
    var taskDirectory = [];
    var taskDirectoryTruncated = false;
    var taskSwitcher = document.getElementById('bs-task-switcher');
    var taskToggle = document.getElementById('bs-task-toggle');
    var taskPanel = document.getElementById('bs-task-options');
    var taskPickerOpen = false;
    var quickPrompts = document.getElementById('bs-quick-prompts');
    var hasMessages = false;
    var busy = false;
    var activeStream = null;
    var composing = false;
    var initialMessage = messages.innerHTML;
    var historyToggle = document.getElementById('bs-history-toggle');
    var historyPanel = document.getElementById('bs-history');
    var historyList = document.getElementById('bs-history-list');
    var historyStatus = document.getElementById('bs-history-status');
    var historyRefresh = document.getElementById('bs-history-refresh');
    var historyMore = document.getElementById('bs-history-more');
    var historyOlder = document.getElementById('bs-history-older');
    var historyMenu = document.getElementById('bs-history-menu');
    var historyDelete = document.getElementById('bs-history-delete');
    var historyRemoved = document.getElementById('bs-history-removed');
    var historyUndo = document.getElementById('bs-history-undo');
    var showingRemoved = false;
    var lastRemoved = null;
    var menuConversation = null;
    var currentLabel = document.getElementById('bs-current-conversation');
    var conversationStatus = document.getElementById('bs-conversation-status');
    var identityToken = AuthStorage.getToken();
    var identityUser = AuthStorage.getUser();
    var identityCleared = false;
    var cartOperations = Object.create(null);
    var historyCursor = null;
    var olderCursor = null;
    var historyLoaded = false;
    var restoreBlocked = false;
    var refreshRequired = false;
    var sessionTitle = '';
    var drafts = Object.create(null);
    var hiddenHistoryKey = storagePrefix + 'hidden-history:' + (identityUser || '');
    var hiddenHistory = new Set();
    // These are the only persisted keys owned by the retired assistant client.
    [sessionStorage, localStorage].forEach(function (storage) {
        try {
            for (var index = storage.length - 1; index >= 0; index--) {
                var key = storage.key(index);
                if (key && /^(support-conversation:|support-hidden-history:)/.test(key)) storage.removeItem(key);
            }
        } catch (_) { /* A blocked store must not prevent an empty consultation. */ }
    });
    try {
        var savedHidden = JSON.parse(localStorage.getItem(hiddenHistoryKey) || '[]');
        if (Array.isArray(savedHidden)) savedHidden.forEach(function (id) { if (typeof id === 'string') hiddenHistory.add(id); });
    } catch (_) { /* An unavailable browser store must not affect server history. */ }

    function sameIdentity() {
        return identityToken === AuthStorage.getToken() && identityUser === AuthStorage.getUser();
    }

    function checkIdentity() {
        if (sameIdentity()) return;
        if (!identityCleared) {
            if (activeStream) activeStream.abort();
            identityCleared = true;
            drafts = Object.create(null);
            cartOperations = Object.create(null);
            conversation = pending = null;
            resetOrderContext();
            selectedBundle = null;
            historyCursor = olderCursor = null;
            input.value = '';
            fillPreferences({});
            preferenceStatus.textContent = '登录账号已变化，请刷新页面后继续。';
            historyList.textContent = '';
            messages.innerHTML = initialMessage;
            hasMessages = false;
            sessionStorage.removeItem(storageKey);
            closeHistory();
            updateSession();
            conversationStatus.textContent = '登录账号已变化，请刷新页面后继续。';
            setBusy(true);
        }
        var error = new Error('登录账号已变化，请刷新页面后继续。');
        error.status = 401;
        throw error;
    }

    function ensureIdentity() {
        if (refreshRequired) return false;
        try { checkIdentity(); return true; }
        catch (error) { return false; }
    }

    function requireRefresh() {
        if (refreshRequired) return;
        refreshRequired = restoreBlocked = true;
        if (activeStream) activeStream.abort();
        conversation = pending = selectedBundle = null;
        resetOrderContext();
        drafts = Object.create(null);
        cartOperations = Object.create(null);
        historyCursor = olderCursor = null;
        historyLoaded = false;
        input.value = '';
        try { sessionStorage.removeItem(storageKey); } catch (_) { /* Refresh still remains required. */ }
        messages.innerHTML = initialMessage;
        hasMessages = false;
        historyList.textContent = '';
        closeHistory();
        updateSession();
        var notice = addMessage('智能客服已更新或原咨询已失效，请刷新页面后开始新咨询。旧问题不会自动重发。', 'assistant');
        var refresh = document.createElement('a');
        refresh.className = 'bs-navigation-link';
        refresh.href = '/buyer_support.html';
        refresh.textContent = '刷新智能客服';
        notice.parentNode.appendChild(refresh);
        conversationStatus.textContent = '请刷新页面后继续，旧问题不会自动重发。';
        setBusy(false);
    }

    function initializeSupportContract(value) {
        if (value !== 'focused-query-v1' && value !== 'recommendation-tasks-v1') return;
        if (value === supportContract) return;
        supportContract = value;
        storagePrefix = 'support-' + supportContract + ':';
        storageKey = storagePrefix + 'conversation:' + (identityUser || '');
        hiddenHistoryKey = storagePrefix + 'hidden-history:' + (identityUser || '');
        hiddenHistory = new Set();
        try {
            var saved = JSON.parse(localStorage.getItem(hiddenHistoryKey) || '[]');
            if (Array.isArray(saved)) saved.forEach(function (id) { if (typeof id === 'string') hiddenHistory.add(id); });
        } catch (_) { /* Contract initialization can still open a fresh consultation. */ }
    }

    async function api(path, method, data) {
        checkIdentity();
        var token = AuthStorage.getToken();
        if (!token) throw new Error('请先登录后再使用智能客服。');
        var response;
        var headers = { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token };
        if (/^(chat\/|conversations\/)/.test(path)) headers['X-Support-Contract'] = supportContract;
        try {
            response = await fetch('/v1/support/' + path, {
                method: method || 'GET',
                headers: headers,
                body: data === undefined ? undefined : JSON.stringify(data)
            });
        } catch (networkError) { checkIdentity(); throw networkError; }
        checkIdentity();
        var result;
        try { result = await response.json(); }
        catch (parseError) { checkIdentity(); throw new Error('服务响应异常，请稍后重试。'); }
        checkIdentity();
        if (path === 'preferences/' && !method && !conversation && !pending) {
            initializeSupportContract(result.support_contract ||
                (response.headers && response.headers.get('X-Support-Contract')));
        }
        if (!response.ok) {
            var error = new Error(result.error || '暂时无法回答，请稍后重试。');
            error.status = response.status;
            error.errorCode = result.error_code || '';
            if (typeof result.retryable === 'boolean') error.retryable = result.retryable;
            if (error.errorCode === 'SUPPORT_CONTRACT_CHANGED' || error.errorCode === 'CONVERSATION_NOT_FOUND') requireRefresh();
            throw error;
        }
        return result;
    }

    async function downloadKnowledgePdf(event, url, link, label) {
        event.preventDefault();
        if (link.dataset.loading === 'true') return;
        link.dataset.loading = 'true';
        try {
            checkIdentity();
            var response = await fetch(url.href, {
                headers: { Authorization: 'Bearer ' + identityToken }, redirect: 'error', cache: 'no-store'
            });
            checkIdentity();
            if (!response.ok) throw new Error(response.status === 503 ? '资料服务暂不可用' : '资料不可访问或已撤回');
            var blob = await response.blob();
            checkIdentity();
            var objectUrl = URL.createObjectURL(blob);
            var download = document.createElement('a');
            download.href = objectUrl;
            download.download = 'knowledge-' + url.pathname.split('/')[5] + '.pdf';
            document.body.appendChild(download);
            download.click();
            download.remove();
            window.setTimeout(function () { URL.revokeObjectURL(objectUrl); }, 60000);
            link.textContent = label;
        } catch (error) {
            if (sameIdentity()) link.textContent = label + '（' + (error.message || '下载失败') + '）';
        } finally { delete link.dataset.loading; }
    }

    function uuid() {
        var bytes = new Uint8Array(16);
        window.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 15) | 64;
        bytes[8] = (bytes[8] & 63) | 128;
        var hex = Array.from(bytes, function (byte) { return byte.toString(16).padStart(2, '0'); }).join('');
        return hex.slice(0, 8) + '-' + hex.slice(8, 12) + '-' + hex.slice(12, 16) + '-' + hex.slice(16, 20) + '-' + hex.slice(20);
    }

    function setBusy(value) {
        busy = value || !sameIdentity() || refreshRequired;
        if (busy) { closeHistoryMenu(false); closeTaskPicker(false); }
        send.disabled = busy || restoreBlocked;
        newConversation.disabled = busy;
        historyToggle.disabled = busy;
        historyRefresh.disabled = busy;
        historyMore.disabled = busy;
        historyOlder.disabled = busy;
        historyList.querySelectorAll('button').forEach(function (button) { button.disabled = busy; });
        messages.querySelectorAll('.bs-bundle-tabs button').forEach(function (button) { button.disabled = busy; });
        renderTaskDirectory();
        updateQuickPrompts();
    }

    function validTaskSummary(value) {
        return value && typeof value === 'object' && !Array.isArray(value) &&
            typeof value.id === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value.id) &&
            typeof value.title === 'string' && value.title.length > 0 && value.title.length <= 80 &&
            Number.isSafeInteger(value.revision) && value.revision > 0 &&
            ['pending', 'completed', 'cancelled', 'expired'].indexOf(value.status) >= 0;
    }

    function updateTaskDirectory(result) {
        if (!Object.prototype.hasOwnProperty.call(result, 'task_directory')) return;
        taskSummary = validTaskSummary(result.task_summary) ? result.task_summary : null;
        taskDirectory = Array.isArray(result.task_directory) ?
            result.task_directory.slice(0, 5).filter(validTaskSummary) : [];
        taskDirectoryTruncated = result.task_directory_truncated === true;
        renderTaskDirectory();
    }

    function closeTaskPicker(returnFocus) {
        taskPickerOpen = false;
        taskPanel.hidden = true;
        taskToggle.setAttribute('aria-expanded', 'false');
        if (returnFocus && !taskToggle.hidden && !taskToggle.disabled) taskToggle.focus();
    }

    function updateQuickPrompts() {
        quickPrompts.hidden = !!conversation || hasMessages || busy || restoreBlocked || refreshRequired || !sameIdentity();
    }

    function renderTaskDirectory() {
        taskPanel.textContent = '';
        var available = taskDirectory.filter(function (task) {
            return ['pending', 'completed'].indexOf(task.status) >= 0;
        });
        taskToggle.hidden = !conversation || available.length < 2 || refreshRequired || !sameIdentity();
        taskSwitcher.hidden = taskToggle.hidden;
        taskToggle.disabled = busy || restoreBlocked;
        if (taskToggle.hidden) { closeTaskPicker(false); return; }
        taskPanel.hidden = !taskPickerOpen;
        taskToggle.setAttribute('aria-expanded', String(taskPickerOpen));
        available.forEach(function (task) {
            var button = document.createElement('button');
            var isCurrent = taskSummary && taskSummary.id === task.id;
            button.type = 'button';
            button.textContent = task.title;
            button.setAttribute('aria-pressed', String(!!isCurrent));
            button.disabled = busy || restoreBlocked || !!isCurrent;
            button.addEventListener('click', async function () {
                if (busy || !ensureIdentity() || !conversation) return;
                var draft = input.value;
                var ownerConversation = conversation.conversation_id;
                var succeeded = await submitQuestion('切换推荐任务', {task_id: task.id, expected_revision: task.revision});
                if (!sameIdentity() || refreshRequired || !conversation || conversation.conversation_id !== ownerConversation) return;
                if (!input.value || input.value === '切换推荐任务') input.value = draft;
                if (succeeded) closeTaskPicker(true);
            });
            taskPanel.appendChild(button);
        });
        if (taskDirectoryTruncated) {
            var notice = document.createElement('small');
            notice.textContent = '要继续其他推荐，可在消息中说明。';
            taskPanel.appendChild(notice);
        }
    }

    taskToggle.addEventListener('click', function () {
        if (busy || restoreBlocked || !ensureIdentity() || taskToggle.hidden) return;
        closeHistory();
        taskPickerOpen = !taskPickerOpen;
        renderTaskDirectory();
    });
    taskSwitcher.addEventListener('keydown', function (event) {
        if (event.key !== 'Escape' || !taskPickerOpen) return;
        event.preventDefault();
        closeTaskPicker(true);
    });

    function addMessage(text, kind, container) {
        var item = document.createElement('div');
        item.className = 'bs-message bs-' + kind;
        var body = document.createElement('div');
        var bubble = document.createElement('div');
        bubble.className = 'bs-bubble';
        bubble.textContent = text;
        body.appendChild(bubble);
        item.appendChild(body);
        (container || messages).appendChild(item);
        if (!container) messages.scrollTop = messages.scrollHeight;
        return bubble;
    }

    function clearOrderSelection() {
        selectedOrder = null;
        orderSelection.textContent = '';
        orderSelection.hidden = true;
    }

    function resetOrderContext() {
        clearOrderSelection();
        orderChoiceButtons.forEach(function (button) { button.disabled = true; });
        orderChoiceButtons = [];
        orderDisplayRevision = 0;
    }

    var orderFields = {
        payment_status: { label: '付款状态', values: {paid: '已付款', unpaid: '待付款', deposit_paid: '已付定金',
            balance_due: '待付尾款', unknown: '暂无法确认'} },
        shipping_status: { label: '发货状态', values: {not_shipped: '尚未发货', shipped: '已发货', unknown: '暂无法确认'} }
    };
    var orderStatusColors = {
        待付款: 'waiting', 待付定金: 'waiting', 待付尾款: 'waiting', 待发货: 'waiting',
        待收货: 'progress', 试用中: 'progress', 退货中: 'progress', 已付定金: 'progress',
        订单完成: 'complete', 试用完成: 'complete'
    };

    function orderFieldValue(order, field) {
        return Object.hasOwn(orderFields, field) && Object.hasOwn(orderFields[field].values, order[field]) ?
            orderFields[field].values[order[field]] : '';
    }

    function compactOrderAnswer(answer, orderResult, hasOrderCenter) {
        if (orderResult.status !== 'success' || typeof answer !== 'string') return null;
        var query = orderResult.query || {};
        var summaries = orderResult.orders.map(function (order) {
            if (!order.reference || !order.created_date || !order.order_status) return '';
            var line = order.reference + '（' + order.created_date + '）：' + order.order_status;
            var field = orderFieldValue(order, query.topic);
            if (field) line += '；' + orderFields[query.topic].label + '：' + field;
            return line + '。';
        });
        if (summaries.includes('')) return null;
        var paragraphs = answer.split(/\r?\n\r?\n/);
        var orderIndex = paragraphs.findIndex(function (paragraph) {
            var lines = paragraph.split(/\r?\n/);
            return summaries.every(function (summary) { return lines.includes(summary); });
        });
        if (orderIndex === -1) return null;

        // 只合并能与结构化结果逐条对应的摘要，保留同轮其他答复。
        var notes = [];
        var orderNotes = new Set(['订单状态以订单详情为准。', '付款状态依据订单业务状态解释，不代表独立的支付到账核验。']);
        var date = query.filters && query.filters.created_date;
        if (date) orderNotes.add('创建日期：' + date.start + ' 至 ' + date.end + '（北京时间，含首尾日期）。');
        var centerNotice = '以上展示该范围内最近的' + summaries.length + '笔订单；完整浏览请进入订单中心。';
        var remaining = paragraphs[orderIndex].split(/\r?\n/).filter(function (line) {
            if (summaries.includes(line) || (hasOrderCenter && line === centerNotice)) return false;
            if (!orderNotes.has(line)) return true;
            notes.push(line);
            return false;
        });
        paragraphs[orderIndex] = remaining.join('\n');
        return {answer: paragraphs.filter(Boolean).join('\n\n'), notes: notes};
    }

    function showOrderCards(bubble, result, centerLink) {
        var orders = result.order_result && result.order_result.orders;
        var boundary = result.order_display_boundary || (Array.isArray(orders) && orders.length ? 'replace' : null);
        var revision = result.revision;
        if (boundary && Number.isInteger(revision) && revision >= orderDisplayRevision) {
            resetOrderContext();
            orderDisplayRevision = revision;
        }
        if (!Array.isArray(orders) || !orders.length) return false;

        var topic = result.order_result.query && result.order_result.query.topic;
        var cards = document.createElement('div');
        cards.className = 'bs-order-list';
        orders.forEach(function (order, index) {
            if (!order || typeof order.detail_url !== 'string' || !/^\/buyer_orders\.html#support-order=os-[a-p]{64}$/.test(order.detail_url)) return;

            var card = document.createElement('details');
            card.className = 'bs-order-preview';
            var summary = document.createElement('summary');
            var title = document.createElement('span');
            title.className = 'bs-order-title';
            title.textContent = order.reference;
            summary.appendChild(title);

            var status = document.createElement('span');
            status.className = 'bs-order-status';
            status.dataset.tone = Object.hasOwn(orderStatusColors, order.order_status) ? orderStatusColors[order.order_status] : 'neutral';
            status.textContent = order.order_status || '状态暂无法确认';
            summary.appendChild(status);

            var subline = document.createElement('span');
            subline.className = 'bs-order-subline';
            if (order.created_date) {
                var date = document.createElement('time');
                date.dateTime = order.created_date;
                date.textContent = order.created_date;
                subline.appendChild(date);
            }
            var requestedStatus = orderFieldValue(order, topic);
            if (requestedStatus) {
                var requested = document.createElement('span');
                requested.className = 'bs-order-requested';
                requested.textContent = orderFields[topic].label + '：' + requestedStatus;
                subline.appendChild(requested);
            }
            if (subline.children.length) summary.appendChild(subline);
            card.appendChild(summary);

            var preview = document.createElement('div');
            preview.className = 'bs-order-overview';
            var facts = document.createElement('dl');
            facts.className = 'bs-order-facts';
            Object.keys(orderFields).forEach(function (field) {
                var value = orderFieldValue(order, field);
                if (!value || field === topic) return;
                var fact = document.createElement('div');
                var label = document.createElement('dt');
                label.textContent = orderFields[field].label;
                var detail = document.createElement('dd');
                detail.textContent = value;
                fact.appendChild(label);
                fact.appendChild(detail);
                facts.appendChild(fact);
            });
            if (facts.children.length) preview.appendChild(facts);

            var actions = document.createElement('div');
            actions.className = 'bs-order-actions';
            var choose = document.createElement('button');
            choose.type = 'button';
            choose.className = 'bs-order-choose';
            choose.textContent = '选中继续问';
            choose.disabled = !Number.isInteger(revision) || revision !== orderDisplayRevision;
            choose.addEventListener('click', function () {
                if (busy || restoreBlocked || choose.disabled || revision !== orderDisplayRevision || !ensureIdentity()) return;
                selectedOrder = {reference: '第' + (index + 1) + '笔订单', label: order.reference, revision: revision};
                orderSelection.textContent = '';
                var selection = document.createElement('span');
                selection.textContent = '已选中 ' + order.reference;
                orderSelection.appendChild(selection);
                var clear = document.createElement('button');
                clear.type = 'button';
                clear.textContent = '取消选择';
                clear.addEventListener('click', clearOrderSelection);
                orderSelection.appendChild(clear);
                orderSelection.hidden = false;
                if (!input.value.trim()) input.value = '请查看这笔订单的状态';
                input.focus();
                delete card.dataset.hoverOpened;
                card.open = false;
            });
            orderChoiceButtons.push(choose);
            actions.appendChild(choose);
            var link = document.createElement('a');
            link.className = 'bs-order-link';
            link.href = order.detail_url;
            link.textContent = '打开订单详情';
            link.setAttribute('aria-label', '查看' + order.reference + '的订单详情');
            actions.appendChild(link);
            preview.appendChild(actions);
            card.appendChild(preview);
            card.addEventListener('mouseenter', function () {
                if (!card.open) {
                    card.dataset.hoverOpened = 'true';
                    card.open = true;
                }
            });
            summary.addEventListener('click', function (event) {
                // 悬停刚展开时，首次点击保持展开，防止原生 details 立即收起。
                if (card.dataset.hoverOpened === 'true') {
                    event.preventDefault();
                    delete card.dataset.hoverOpened;
                }
            });
            card.addEventListener('mouseleave', function () {
                if (card.dataset.hoverOpened !== 'true' || card.contains(document.activeElement)) return;
                delete card.dataset.hoverOpened;
                card.open = false;
            });
            card.addEventListener('keydown', function (event) {
                if (event.key !== 'Escape' || !card.open) return;
                delete card.dataset.hoverOpened;
                card.open = false;
                summary.focus();
            });
            cards.appendChild(card);
        });
        if (!cards.children.length) return false;

        var section = document.createElement('section');
        section.className = 'bs-order-group';
        var header = document.createElement('header');
        header.className = 'bs-order-header';
        var heading = document.createElement('h3');
        heading.textContent = orders.some(function (order) { return order && /^近期订单/.test(order.reference); }) ?
            '近期订单' : '订单查询结果';
        section.setAttribute('aria-label', heading.textContent);
        header.appendChild(heading);
        if (centerLink) header.appendChild(centerLink);
        section.appendChild(header);
        section.appendChild(cards);

        var display = cards.children.length === orders.length ?
            compactOrderAnswer(result.answer, result.order_result, Boolean(centerLink)) : null;
        if (display) {
            bubble.textContent = display.answer;
            bubble.hidden = !display.answer;
            if (display.notes.length) {
                var notes = document.createElement('div');
                notes.className = 'bs-order-notes';
                display.notes.forEach(function (text) {
                    var note = document.createElement('p');
                    note.textContent = text;
                    notes.appendChild(note);
                });
                section.appendChild(notes);
            }
        }
        bubble.parentNode.appendChild(section);
        return true;
    }

    function resultLinks(actions) {
        var links = new Map();
        if (!Array.isArray(actions) || actions.length > 2) return links;
        var targets = {
            buyer_orders: { href: '/buyer_orders.html', label: '进入订单中心' },
            buyer_products: { href: '/buyer_products.html', label: '进入商品采购' }
        };
        actions.forEach(function (action) {
            if (!action || typeof action !== 'object' || Array.isArray(action) ||
                Object.keys(action).length !== 2 || action.type !== 'navigate' || typeof action.target !== 'string' ||
                !Object.hasOwn(targets, action.target) || links.has(action.target)) return;
            var target = targets[action.target];
            var link = document.createElement('a');
            link.className = 'bs-navigation-link';
            link.href = target.href;
            link.textContent = target.label;
            links.set(action.target, link);
        });
        return links;
    }

    function showResult(bubble, result, historicalAt) {
        bubble.textContent = result.answer;
        var links = resultLinks(result.compliance_blocked ? null : result.actions);
        if (!result.compliance_blocked && showOrderCards(bubble, result, links.get('buyer_orders'))) {
            links.delete('buyer_orders');
        }
        var note = result.intents && result.intents.length ? result.intents.map(function (intent) { return labels[intent] || intent; }).join(' → ') : labels[result.intent] || '智能客服';
        if (result.pii_redacted) note += ' · 已脱敏';
        if (result.memory_used) note += ' · 使用了长期偏好';
        if (historicalAt) {
            var history = '历史记录 · ' + displayTime(historicalAt);
            note = bubble.hidden ? history + ' · 订单状态可能已变化' : note + ' · ' + history + ' · 价格、库存和状态可能已变化';
        }
        if (!bubble.hidden || historicalAt || result.pii_redacted || result.memory_used) {
            var meta = document.createElement('small');
            meta.textContent = note;
            bubble.parentNode.appendChild(meta);
        }
        if (result.knowledge_sources && result.knowledge_sources.length) {
            var sources = document.createElement('small');
            sources.className = 'bs-sources';
            sources.appendChild(document.createTextNode('参考资料：'));
            result.knowledge_sources.forEach(function (source, index) {
                try {
                    var sourceUrl = new URL(source.url, window.location.origin);
                    if (sourceUrl.username || sourceUrl.password) return;
                    var localPdf = sourceUrl.origin === window.location.origin &&
                        /^\/v1\/support\/knowledge\/documents\/[a-f0-9-]{36}\/file$/i.test(sourceUrl.pathname) &&
                        !sourceUrl.search && !sourceUrl.hash;
                    if (!localPdf && (sourceUrl.protocol !== 'https:' || !/^https:\/\//i.test(source.url))) return;
                    if (index) sources.appendChild(document.createTextNode(' · '));
                    var link = document.createElement('a');
                    link.href = sourceUrl.href;
                    link.target = '_blank';
                    link.rel = 'noopener noreferrer';
                    link.textContent = source.title + (source.year ? ' (' + source.year + ')' : '');
                    if (localPdf) {
                        link.removeAttribute('target');
                        var sourceLabel = link.textContent + ' · 第' + source.page_start + '—' + source.page_end + '页（下载PDF）';
                        link.textContent = sourceLabel;
                        link.addEventListener('click', function (event) {
                            downloadKnowledgePdf(event, sourceUrl, link, sourceLabel);
                        });
                    }
                    sources.appendChild(link);
                } catch (error) {
                    // Ignore malformed source URLs in response data.
                }
            });
            bubble.parentNode.appendChild(sources);
        }
        if (result.compliance_blocked) return;
        if (links.size) {
            var navigation = document.createElement('nav');
            navigation.className = 'bs-navigation-actions';
            navigation.setAttribute('aria-label', '业务页面入口');
            links.forEach(function (link) { navigation.appendChild(link); });
            bubble.parentNode.appendChild(navigation);
        }
        if (showBundles(bubble, result, historicalAt)) return;
        if (result.recommendations && result.recommendations.length) {
            var cards = document.createElement('div');
            cards.className = 'bs-products';
            result.recommendations.forEach(function (product) {
                if (!Number.isInteger(product.sku_id) || product.sku_id <= 0) return;
                var card = document.createElement('a');
                card.className = 'bs-product';
                card.href = '/product_details.html?skuid=' + product.sku_id;
                var image = document.createElement('img');
                image.src = '/v1/goods/sku/' + product.sku_id + '/image';
                image.alt = product.product_name || product.name;
                image.loading = 'lazy';
                card.appendChild(image);
                var info = document.createElement('div');
                var title = document.createElement('strong');
                title.textContent = product.product_name || product.name;
                info.appendChild(title);
                if (product.product_name && product.name && product.name !== product.product_name) {
                    var specification = document.createElement('p');
                    specification.textContent = product.name;
                    info.appendChild(specification);
                }
                var price = document.createElement('p');
                if (historicalAt && !product.currency) {
                    price.textContent = '原记录金额 ' + product.price + '（币种未记录） · ' + product.category;
                } else if (!product.currency || product.currency === 'CNY') {
                    price.dataset.basePrice = product.price;
                    price.dataset.category = product.category || '';
                    price.textContent = shownMoney(product.price, 'CNY') + ' · ' + (product.category || '');
                } else {
                    // Old snapshots keep the currency recorded at that time.
                    price.textContent = product.currency + ' ' + product.price + ' · ' + product.category;
                }
                info.appendChild(price);
                var reason = document.createElement('p');
                reason.textContent = (product.reasons || []).join('、');
                info.appendChild(reason);
                card.appendChild(info);
                var entry = document.createElement('div'); entry.className = 'bs-product-entry';
                entry.appendChild(card);
                var action = cartAction(result, {sku_id: product.sku_id}, '加入采购车', 1, true);
                if (action) entry.appendChild(action);
                cards.appendChild(entry);
            });
            bubble.parentNode.appendChild(cards);
        }
    }

    function shownMoney(amount, currency) {
        var text = currency === 'CNY' ? TeaMoney.format(amount, 'CNY') : currency + ' ' + amount;
        var selected = document.getElementById('currency-select').value;
        if (currency === 'CNY' && selected !== 'CNY') text += '（参考 ' + TeaMoney.format(amount, selected) + '）';
        return text;
    }

    function cartAction(result, selection, label, initialQuantity, editable) {
        // 旧记录没有可信请求引用时，不提供无法绑定来源的写操作。
        if (!result.request_id || !/^[0-9a-f-]{32,36}$/i.test(result.request_id)) return null;
        var group = document.createElement('div');
        group.className = 'bs-cart-actions';
        var quantity;
        if (editable) {
            var quantityLabel = document.createElement('label');
            quantityLabel.textContent = '本次加入件数 ';
            quantity = document.createElement('input');
            quantity.type = 'number'; quantity.min = '1'; quantity.max = '999999999'; quantity.step = '1';
            quantity.value = String(initialQuantity || 1);
            quantity.setAttribute('aria-label', '本次加入采购车的件数');
            quantityLabel.appendChild(quantity); group.appendChild(quantityLabel);
        }
        var button = document.createElement('button');
        button.type = 'button'; button.textContent = label;
        var status = document.createElement('span'); status.setAttribute('role', 'status');
        var link = document.createElement('a'); link.href = '/cart.html'; link.textContent = '查看采购车';
        group.appendChild(button); group.appendChild(link); group.appendChild(status);
        if (quantity) quantity.addEventListener('input', function () { button.disabled = false; button.textContent = label; status.textContent = ''; });
        button.addEventListener('click', async function () {
            if (button.disabled || !ensureIdentity()) return;
            var count = quantity ? Number(quantity.value) : null;
            if (quantity && (!Number.isInteger(count) || count < 1 || count > 999999999)) {
                status.textContent = '购买件数必须为正整数。'; return;
            }
            var payload = Object.assign({recommendation_request_id: result.request_id}, selection);
            if (quantity) payload.count = count;
            var actionKey = JSON.stringify(payload);
            var operation = cartOperations[actionKey];
            if (!operation) operation = cartOperations[actionKey] = {id: uuid(), complete: false, busy: false};
            if (operation.busy) return;
            if (operation.complete) { status.textContent = '本次操作已加入采购车。'; button.disabled = true; return; }
            operation.busy = true; button.disabled = true; if (quantity) quantity.disabled = true;
            payload.request_id = operation.id;
            status.textContent = '正在核查商品并加入采购车…';
            try {
                checkIdentity();
                var response = await fetch('/v1/carts/' + encodeURIComponent(identityUser) + '/recommendations', {
                    method: 'POST', headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + identityToken},
                    body: JSON.stringify(payload)
                });
                var data = await response.json(); checkIdentity();
                if (!response.ok || data.code !== 200) throw new Error(data.error || '加入失败，请重试同一次操作。');
                syncCartCount(data.data && data.data.carts_count);
                operation.complete = true; button.textContent = '已加入';
                status.textContent = data.replayed ? '已确认此前加入成功，没有重复添加。' : '已加入本人采购车，未下单、未锁定库存。';
            } catch (error) {
                if (sameIdentity()) status.textContent = error.message || '结果尚未确认，请重试同一次操作。';
            } finally {
                operation.busy = false; button.disabled = operation.complete;
                if (quantity) quantity.disabled = false;
            }
        });
        return group;
    }

    function syncCartCount(count) {
        if (count === null || count === undefined) return;
        var value = Number(count);
        if (!Number.isSafeInteger(value) || value < 0) return;
        // 后端返回采购车商品种类数；存储受限时仍即时更新当前页图标。
        try { if (typeof AuthStorage !== 'undefined' && AuthStorage.setCount) AuthStorage.setCount(value); } catch (_) {}
        if (document.querySelectorAll) document.querySelectorAll('#cart-count,.my_cart_count').forEach(function (node) {
            node.textContent = String(value);
        });
    }

    function amountCents(value) {
        if (!/^\d+(?:\.\d{1,2})?$/.test(String(value))) return null;
        var parts = String(value).split('.');
        var cents = Number(parts[0]) * 100 + Number(((parts[1] || '') + '00').slice(0, 2));
        return Number.isSafeInteger(cents) ? cents : null;
    }

    function showBundles(bubble, result, historicalAt) {
        if (!Array.isArray(result.recommendation_bundles) || !result.recommendation_bundles.length) return false;
        var bundles = result.recommendation_bundles.slice(0, 3);
        // Reject a whole malformed plan rather than silently dropping a priced line.
        var valid = bundles.every(function (bundle) {
            if (!/^bundle-[0-9a-f]{12}$/.test(bundle.bundle_id) || !Array.isArray(bundle.items) ||
                !bundle.items.length || bundle.items.length > 4 || typeof bundle.currency !== 'string') return false;
            var sum = 0;
            var good = bundle.items.every(function (item) {
                var price = amountCents(item.price), subtotal = amountCents(item.line_subtotal);
                if (!Number.isInteger(item.sku_id) || item.sku_id <= 0 || !Number.isSafeInteger(item.quantity) ||
                    item.quantity < 1 || price === null || subtotal === null ||
                    price * item.quantity !== subtotal || (item.currency && item.currency !== bundle.currency)) return false;
                sum += subtotal;
                return Number.isSafeInteger(sum);
            });
            return good && sum === amountCents(bundle.subtotal);
        });
        if (!valid) {
            var warning = document.createElement('small');
            warning.textContent = '方案明细暂无法完整展示，请重新获取搭配。';
            bubble.parentNode.appendChild(warning);
            return true;
        }
        var section = document.createElement('section');
        section.className = 'bs-bundles';
        section.setAttribute('aria-label', '总价搭配方案');
        var tabs = document.createElement('div');
        tabs.className = 'bs-bundle-tabs';
        tabs.setAttribute('role', 'group');
        tabs.setAttribute('aria-label', '切换搭配方案');
        var panel = document.createElement('div');
        panel.className = 'bs-bundle-panel';
        panel.setAttribute('aria-live', 'polite');
        section.appendChild(tabs);
        section.appendChild(panel);
        bubble.parentNode.appendChild(section);
        var answer = bubble.textContent;
        var active = Math.max(0, bundles.findIndex(function (bundle) { return bundle.bundle_id === result.primary_bundle_id; }));
        var buttons = bundles.map(function (bundle, index) {
            var button = document.createElement('button');
            button.type = 'button';
            button.textContent = '方案' + (bundle.position || index + 1);
            button.disabled = busy;
            button.addEventListener('click', function () {
                if (busy || !ensureIdentity()) return;
                active = index;
                render();
                if (conversation && result.conversation_id === conversation.conversation_id && result.request_id) {
                    selectedBundle = { request_id: result.request_id, bundle_id: bundle.bundle_id };
                    conversationStatus.textContent = '已选择方案' + (bundle.position || index + 1) + '，接下来的商品追问将按这套方案理解。';
                }
            });
            tabs.appendChild(button);
            return button;
        });
        function render() {
            var bundle = bundles[active];
            buttons.forEach(function (button, index) { button.setAttribute('aria-pressed', String(index === active)); });
            panel.textContent = '';
            // A mixed reply may also contain a knowledge/order answer. Keep it intact.
            if (result.presentation_version === 'bundles-v2' && bundle.summary) {
                var summary = bundle.summary;
                if (bundles.length > 1) summary += '\n可以切换下方方案，比较商品和购买件数。';
                if (result.bundle_primary_answer && answer.includes(result.bundle_primary_answer)) {
                    bubble.textContent = answer.replace(result.bundle_primary_answer, summary);
                } else if (result.intent === 'recommendation') bubble.textContent = summary;
            }
            var cards = document.createElement('div');
            cards.className = 'bs-products';
            bundle.items.forEach(function (item) {
                var card = document.createElement('a');
                card.className = 'bs-product';
                card.href = '/product_details.html?skuid=' + item.sku_id;
                var image = document.createElement('img');
                image.src = '/v1/goods/sku/' + item.sku_id + '/image';
                image.alt = item.product_name || item.name || '';
                image.loading = 'lazy';
                card.appendChild(image);
                var info = document.createElement('div');
                var title = document.createElement('strong');
                title.textContent = item.product_name || item.name;
                info.appendChild(title);
                if (item.name && item.name !== item.product_name) {
                    var specification = document.createElement('p');
                    specification.textContent = item.name;
                    info.appendChild(specification);
                }
                var quantity = document.createElement('p');
                quantity.className = 'bs-bundle-quantity';
                quantity.textContent = shownMoney(item.price, bundle.currency) + ' / 件 × ' + item.quantity + '件';
                info.appendChild(quantity);
                var subtotal = document.createElement('p');
                subtotal.textContent = '小计 ' + shownMoney(item.line_subtotal, bundle.currency);
                info.appendChild(subtotal);
                if (item.reasons && item.reasons.length) {
                    var reason = document.createElement('p');
                    reason.textContent = item.reasons.slice(0, 2).join('，');
                    info.appendChild(reason);
                }
                card.appendChild(info);
                var entry = document.createElement('div'); entry.className = 'bs-product-entry';
                entry.appendChild(card);
                var action = cartAction(result, {bundle_id: bundle.bundle_id, sku_id: item.sku_id}, '仅加入这款', item.quantity, true);
                if (action) entry.appendChild(action);
                cards.appendChild(entry);
            });
            panel.appendChild(cards);
            var total = document.createElement('p');
            total.className = 'bs-bundle-total';
            total.textContent = '商品合计 ' + shownMoney(bundle.subtotal, bundle.currency);
            if (amountCents(bundle.remaining_budget) !== null) total.textContent += ' · 预算余量 ' + shownMoney(bundle.remaining_budget, bundle.currency);
            panel.appendChild(total);
            var units = bundle.items.reduce(function (sum, item) { return sum + item.quantity; }, 0);
            var addBundle = cartAction(result, {bundle_id: bundle.bundle_id}, '整套加入采购车，共' + units + '件', null, false);
            if (addBundle) panel.appendChild(addBundle);
            var notice = document.createElement('small');
            notice.textContent = result.bundle_notice || '商品合计不含运费、税费，价格及可购买状态以下单校验为准。';
            panel.appendChild(notice);
        }
        section.addEventListener('support-currency-change', render);
        render();
        return true;
    }

    function displayTime(value) {
        var date = new Date(value);
        return Number.isNaN(date.getTime()) ? '时间未知' : date.toLocaleString('zh-CN', { hour12: false });
    }

    function closeHistory() {
        closeHistoryMenu(false);
        historyPanel.hidden = true;
        historyToggle.setAttribute('aria-expanded', 'false');
    }

    function closeHistoryMenu(restoreFocus) {
        var target = menuConversation;
        menuConversation = null;
        historyMenu.hidden = true;
        if (target) {
            target.button.setAttribute('aria-expanded', 'false');
            if (restoreFocus && target.button.isConnected) target.button.focus();
        }
    }

    function openHistoryMenu(event, item, button, keyboard) {
        if (busy || !ensureIdentity()) return;
        event.preventDefault();
        closeHistoryMenu(false);
        menuConversation = { id: item.conversation_id, title: item.title, button: button };
        button.setAttribute('aria-expanded', 'true');
        historyMenu.hidden = false;
        var rect = button.getBoundingClientRect();
        var x = keyboard ? rect.left : event.clientX;
        var y = keyboard ? rect.bottom : event.clientY;
        historyMenu.style.left = Math.max(8, Math.min(x, window.innerWidth - historyMenu.offsetWidth - 8)) + 'px';
        historyMenu.style.top = Math.max(8, Math.min(y, window.innerHeight - historyMenu.offsetHeight - 8)) + 'px';
        historyDelete.focus();
    }

    historyDelete.addEventListener('click', async function () {
        var target = menuConversation;
        if (!target || busy || !ensureIdentity()) return;
        closeHistoryMenu(true);
        setBusy(true);
        historyStatus.textContent = '正在移出列表…';
        try {
            var nextHidden = new Set(hiddenHistory); nextHidden.add(target.id);
            localStorage.setItem(hiddenHistoryKey, JSON.stringify(Array.from(nextHidden)));
            hiddenHistory = nextHidden;
            lastRemoved = target.id;
            historyUndo.hidden = false;
            saveDraft();
            var deletingCurrent = conversation && conversation.conversation_id === target.id;
            if (!conversation) {
                try {
                    var saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null');
                    deletingCurrent = saved && saved.conversation_id === target.id;
                } catch (error) { /* An invalid saved reference is not an active conversation. */ }
            }
            if (deletingCurrent) {
                conversation = pending = null;
                restoreBlocked = false;
                olderCursor = null;
                sessionTitle = '';
                input.value = '';
                messages.innerHTML = initialMessage;
                hasMessages = false;
                try { sessionStorage.removeItem(storageKey); } catch (_) { /* The persisted hidden ID prevents automatic restore. */ }
                conversationStatus.textContent = '可开始新咨询。';
            }
            historyList.querySelectorAll('[data-conversation-id]').forEach(function (row) {
                if (row.dataset.conversationId === target.id) row.remove();
            });
            updateSession();
            historyStatus.textContent = historyList.children.length ? '对话已移出列表。' :
                (historyCursor ? '本页咨询已移出，可加载更多咨询。' : '列表为空，可从“已移出咨询”恢复。');
        } catch (error) {
            if (sameIdentity()) historyStatus.textContent = '浏览器未能保存移出操作，咨询仍保留在列表中。';
        } finally {
            setBusy(false);
            if (sameIdentity()) historyRefresh.focus();
        }
    });
    async function restoreHiddenHistory(id) {
        if (busy || !ensureIdentity()) return;
        try {
            var nextHidden = new Set(hiddenHistory); nextHidden.delete(id);
            localStorage.setItem(hiddenHistoryKey, JSON.stringify(Array.from(nextHidden)));
            hiddenHistory = nextHidden;
            if (id === lastRemoved) { lastRemoved = null; historyUndo.hidden = true; }
            var loaded = await loadHistory(true);
            if (!sameIdentity()) return;
            if (loaded) historyStatus.textContent = '咨询已恢复到历史列表。';
        } catch (_) { if (sameIdentity()) historyStatus.textContent = '浏览器未能保存恢复操作，请稍后重试。'; }
    }
    historyRemoved.addEventListener('click', function () {
        if (busy || !ensureIdentity()) return;
        showingRemoved = !showingRemoved;
        historyRemoved.textContent = showingRemoved ? '返回历史咨询' : '已移出咨询';
        loadHistory(true);
    });
    historyUndo.addEventListener('click', function () { if (lastRemoved) return restoreHiddenHistory(lastRemoved); });
    historyMenu.addEventListener('keydown', function (event) {
        if (event.key === 'Escape' || event.key === 'Tab') {
            if (event.key === 'Escape') event.preventDefault();
            closeHistoryMenu(true);
        }
    });
    document.addEventListener('pointerdown', function (event) {
        if (!historyMenu.contains(event.target)) closeHistoryMenu(false);
        if (!taskSwitcher.contains(event.target)) closeTaskPicker(false);
    });
    window.addEventListener('resize', function () { closeHistoryMenu(false); });
    document.addEventListener('scroll', function () { closeHistoryMenu(false); }, true);

    function updateSession() {
        if (!conversation) {
            taskSummary = null;
            taskDirectory = [];
            taskDirectoryTruncated = false;
            renderTaskDirectory();
        }
        updateQuickPrompts();
        currentLabel.textContent = conversation ? '当前咨询：' + (sessionTitle || '历史咨询') : '当前：新咨询';
        historyOlder.hidden = !conversation || !olderCursor;
        historyOlder.parentNode.hidden = historyOlder.hidden;
        historyList.querySelectorAll('[data-conversation-id]').forEach(function (button) {
            var trigger = button.querySelector('.bs-history-item') || button;
            if (conversation && button.dataset.conversationId === conversation.conversation_id) trigger.setAttribute('aria-current', 'true');
            else trigger.removeAttribute('aria-current');
        });
    }

    function saveDraft() {
        drafts[conversation ? conversation.conversation_id : 'new'] = { text: input.value, pending: pending };
    }

    function renderTurns(turns, prepend) {
        if (turns.length) hasMessages = true;
        var fragment = document.createDocumentFragment();
        turns.forEach(function (turn) {
            addMessage(turn.message, 'user', fragment);
            showResult(addMessage('', 'assistant', fragment), turn.response, turn.created_at || 'unknown');
        });
        if (prepend) messages.insertBefore(fragment, messages.firstChild);
        else messages.appendChild(fragment);
    }

    async function loadConversation(id) {
        var result = await api('conversations/' + encodeURIComponent(id) + '/?limit=20');
        saveDraft();
        conversation = { conversation_id: result.conversation_id, revision: result.revision };
        closeTaskPicker(false);
        updateTaskDirectory(result);
        resetOrderContext();
        sessionTitle = result.title;
        var draft = drafts[result.conversation_id];
        input.value = draft ? draft.text : '';
        pending = draft ? draft.pending : null;
        selectedBundle = null;
        sessionStorage.setItem(storageKey, JSON.stringify(conversation));
        olderCursor = result.next_before_sequence || null;
        restoreBlocked = false;
        messages.innerHTML = result.turns.length ? '' : initialMessage;
        renderTurns(result.turns, false);
        updateSession();
        conversationStatus.textContent = '已打开历史咨询；旧回复仅供回看，可继续提问。';
        messages.scrollTop = messages.scrollHeight;
    }

    async function switchConversation(id) {
        if (busy || !ensureIdentity()) return;
        setBusy(true);
        historyStatus.textContent = '正在打开咨询…';
        try {
            await loadConversation(id);
            closeHistory();
            input.focus();
        } catch (error) {
            historyStatus.textContent = error.message || '咨询加载失败，请重试。';
        } finally { setBusy(false); }
    }

    async function loadHistory(reset) {
        if (busy || !ensureIdentity()) return;
        setBusy(true);
        historyList.setAttribute('aria-busy', 'true');
        historyStatus.textContent = '正在加载历史咨询…';
        try {
            var path = 'conversations/?limit=20' + (!reset && historyCursor ? '&cursor=' + encodeURIComponent(historyCursor) : '');
            var result = await api(path);
            if (reset) historyList.textContent = '';
            result.conversations.forEach(function (item) {
                if (hiddenHistory.has(item.conversation_id) !== showingRemoved) return;
                if (Array.from(historyList.children).some(function (row) { return row.dataset.conversationId === item.conversation_id; })) return;
                var row = document.createElement('div');
                row.className = 'bs-history-row';
                row.dataset.conversationId = item.conversation_id;
                var button = document.createElement('button');
                button.type = 'button';
                button.className = 'bs-history-item';
                button.setAttribute('aria-haspopup', 'menu');
                button.setAttribute('aria-controls', 'bs-history-menu');
                button.setAttribute('aria-expanded', 'false');
                var title = document.createElement('strong');
                title.textContent = item.title;
                var detail = document.createElement('small');
                detail.textContent = displayTime(item.updated_at) + ' · ' + item.turn_count + ' 轮';
                button.appendChild(title);
                button.appendChild(detail);
                button.addEventListener('click', function () {
                    if (showingRemoved) restoreHiddenHistory(item.conversation_id);
                    else switchConversation(item.conversation_id);
                });
                if (showingRemoved) button.setAttribute('aria-label', '恢复咨询：' + item.title);
                button.addEventListener('contextmenu', function (event) { if (!showingRemoved) openHistoryMenu(event, item, button, false); });
                button.addEventListener('keydown', function (event) {
                    if (!showingRemoved && (event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10'))) {
                        openHistoryMenu(event, item, button, true);
                    }
                });
                row.appendChild(button);
                if (!showingRemoved) {
                    var menuButton = document.createElement('button');
                    menuButton.type = 'button';
                    menuButton.className = 'bs-history-actions';
                    menuButton.textContent = '⋯';
                    menuButton.setAttribute('aria-label', '咨询操作：' + item.title);
                    menuButton.setAttribute('aria-haspopup', 'menu');
                    menuButton.setAttribute('aria-controls', 'bs-history-menu');
                    menuButton.setAttribute('aria-expanded', 'false');
                    menuButton.addEventListener('click', function (event) {
                        openHistoryMenu(event, item, menuButton, true);
                    });
                    row.appendChild(menuButton);
                }
                historyList.appendChild(row);
            });
            historyCursor = result.next_cursor || null;
            historyMore.hidden = !historyCursor;
            historyLoaded = true;
            historyStatus.textContent = showingRemoved ? '仅本账号本浏览器移出的咨询，点击一项即可恢复；可加载更多。' :
                (historyList.children.length ? '按最近更新时间排序，点击咨询可继续聊天。' : '本页没有可见咨询，可加载更多或查看“已移出咨询”。');
            updateSession();
            return true;
        } catch (error) {
            historyStatus.textContent = error.message || '历史咨询加载失败，请刷新列表重试。';
            return false;
        } finally {
            historyList.setAttribute('aria-busy', 'false');
            setBusy(false);
        }
    }

    async function loadOlder() {
        if (busy || !ensureIdentity() || !conversation || !olderCursor) return;
        setBusy(true);
        var previousHeight = messages.scrollHeight;
        var previousTop = messages.scrollTop;
        conversationStatus.textContent = '正在加载更早记录…';
        try {
            var result = await api('conversations/' + encodeURIComponent(conversation.conversation_id) + '/?limit=20&before_sequence=' + olderCursor);
            renderTurns(result.turns, true);
            olderCursor = result.next_before_sequence || null;
            updateSession();
            messages.scrollTop = previousTop + messages.scrollHeight - previousHeight;
            conversationStatus.textContent = olderCursor ? '已加载更早记录，可继续向前查看。' : '已显示该咨询的全部记录。';
            // Loading older pages does not advance the revision of the latest
            // messages shown here; an external update must still cause 409.
        } catch (error) {
            conversationStatus.textContent = error.message || '更早记录加载失败，请重试。';
        } finally { setBusy(false); }
    }

    async function restoreConversation() {
        var saved;
        try { saved = JSON.parse(sessionStorage.getItem(storageKey) || 'null'); }
        catch (error) { sessionStorage.removeItem(storageKey); return; }
        if (!saved || !saved.conversation_id) return;
        if (hiddenHistory.has(saved.conversation_id)) { sessionStorage.removeItem(storageKey); return; }
        try {
            await loadConversation(saved.conversation_id);
        } catch (error) {
            if (error.errorCode === 'SUPPORT_CONTRACT_CHANGED' || error.status === 404) {
                requireRefresh();
            } else if (error.status === 401) {
                sessionStorage.removeItem(storageKey);
                conversation = null;
                restoreBlocked = false;
            } else {
                restoreBlocked = true;
                conversationStatus.textContent = '原咨询尚未恢复，请从历史咨询重新打开，或明确开始新对话。';
            }
            throw error;
        }
    }

    input.addEventListener('compositionstart', function () { composing = true; });
    input.addEventListener('compositionend', function () { composing = false; });
    input.addEventListener('keydown', function (event) {
        if (event.key !== 'Enter' || event.shiftKey || composing || event.isComposing || event.keyCode === 229) return;
        event.preventDefault();
        if (busy || restoreBlocked || event.repeat) return;
        form.requestSubmit(send);
    });

    async function submitQuestion(question, taskSelection) {
        if (busy || restoreBlocked || !question) return;
        try { checkIdentity(); }
        catch (error) { return; }
        if (!AuthStorage.getToken()) { addMessage('请先登录后再使用智能客服。', 'assistant'); return; }
        hasMessages = true;
        setBusy(true);
        input.value = '';
        addMessage(question, 'user');
        var waiting = addMessage('正在整理回复，请稍候…', 'assistant');
        try {
            if (!pending || pending.message !== question ||
                    JSON.stringify(pending.task_selection || null) !== JSON.stringify(taskSelection || null)) {
                pending = { message: question, request_id: uuid() };
                if (conversation) {
                    pending.conversation_id = conversation.conversation_id;
                    pending.expected_revision = conversation.revision;
                    if (taskSelection) pending.task_selection = Object.assign({}, taskSelection);
                    else if (selectedBundle) pending.bundle_selection = Object.assign({}, selectedBundle);
                }
            }
            activeStream = new AbortController();
            var streamStatus = document.createElement('small');
            streamStatus.setAttribute('role', 'status');
            streamStatus.hidden = true;
            waiting.parentNode.appendChild(streamStatus);
            waiting.setAttribute('aria-busy', 'true');
            var hasAnswer = false;
            var result = await SupportStream.chat(pending, {
                token: identityToken, signal: activeStream.signal, checkIdentity: checkIdentity, contract: supportContract,
                onStatus: function (text) {
                    streamStatus.textContent = hasAnswer ? text + '（本轮尚未保存）' : '';
                    if (!hasAnswer) waiting.textContent = text;
                    messages.scrollTop = messages.scrollHeight;
                },
                onAnswer: function (text) {
                    hasAnswer = true;
                    streamStatus.hidden = false;
                    waiting.textContent = text;
                    streamStatus.textContent = '正在完成本轮回复，尚未保存…';
                    messages.scrollTop = messages.scrollHeight;
                }
            });
            if (refreshRequired) return;
            if (!conversation) sessionTitle = question.replace(/\s+/g, ' ').slice(0, 60);
            conversation = { conversation_id: result.conversation_id, revision: result.revision };
            updateTaskDirectory(result);
            sessionStorage.setItem(storageKey, JSON.stringify(conversation));
            pending = null;
            selectedBundle = null;
            clearOrderSelection();
            showResult(waiting, result);
            updateSession();
            conversationStatus.textContent = '咨询已保存，可在“历史咨询”中找回。';
            historyLoaded = false;
            return true;
        } catch (error) {
            if (!sameIdentity()) return;
            if (error.errorCode === 'SUPPORT_CONTRACT_CHANGED' || error.errorCode === 'CONVERSATION_NOT_FOUND') {
                requireRefresh();
                return;
            }
            waiting.textContent = error.message || '网络连接失败，请稍后重试。';
            clearOrderSelection();
            input.value = question;
            conversationStatus.textContent = (error.errorCode || '').indexOf('MEMORY_STORAGE_') === 0 ?
                '长期偏好服务异常；恢复后可继续当前咨询，无须新建对话。' :
                '本轮未收到成功回复，可重试原问题或输入新问题。';
            // Keep the ID only for uncertain network/5xx outcomes, so a retry
            // can replay a possibly committed response without adding a turn.
            if (error.retryable === false || (error.status && error.status < 500)) pending = null;
            if (error.status === 404) selectedBundle = null;
            if (error.status === 409) {
                pending = null;
                try { await restoreConversation(); addMessage('会话已刷新，请重新发送问题。', 'assistant'); }
                catch (restoreError) { addMessage(restoreError.message, 'assistant'); }
            }
            return false;
        } finally {
            if (streamStatus) streamStatus.remove();
            waiting.removeAttribute('aria-busy');
            activeStream = null;
            setBusy(false);
            input.focus();
            messages.scrollTop = messages.scrollHeight;
            if (!historyPanel.hidden && !historyLoaded && sameIdentity()) loadHistory(true);
        }
    }
    form.addEventListener('submit', function (event) {
        event.preventDefault();
        var question = input.value.trim();
        if (question && selectedOrder && selectedOrder.revision === orderDisplayRevision) {
            question = '针对当前展示的' + selectedOrder.reference + '，' + question;
            if (question.length > 1000) {
                conversationStatus.textContent = '问题加上订单引用超过1000字，请缩短后发送。';
                return;
            }
        }
        return submitQuestion(question);
    });

    newConversation.addEventListener('click', function () {
        if (busy || !ensureIdentity()) return;
        saveDraft();
        conversation = null;
        resetOrderContext();
        pending = null;
        selectedBundle = null;
        restoreBlocked = false;
        sessionStorage.removeItem(storageKey);
        messages.innerHTML = initialMessage;
        hasMessages = false;
        sessionTitle = '';
        olderCursor = null;
        input.value = '';
        delete drafts.new;
        updateSession();
        conversationStatus.textContent = '已开启新咨询，旧咨询仍可从“历史咨询”进入。';
        historyLoaded = false;
        input.focus();
        if (!historyPanel.hidden) loadHistory(true);
    });

    historyToggle.addEventListener('click', function () {
        if (busy || !ensureIdentity()) return;
        closeTaskPicker(false);
        if (!historyPanel.hidden) { closeHistory(); return; }
        historyPanel.hidden = false;
        historyToggle.setAttribute('aria-expanded', 'true');
        if (!historyLoaded) loadHistory(true);
    });
    historyRefresh.addEventListener('click', function () { loadHistory(true); });
    historyMore.addEventListener('click', function () { if (historyCursor) loadHistory(false); });
    historyOlder.addEventListener('click', loadOlder);
    historyPanel.addEventListener('keydown', function (event) {
        if (event.key === 'Escape') { closeHistory(); historyToggle.focus(); }
    });
    window.addEventListener('storage', function () {
        if (!sameIdentity()) { try { checkIdentity(); } catch (error) { /* Page awaits refresh. */ } }
    });
    window.addEventListener('pagehide', function () { if (activeStream) activeStream.abort(); });
    window.addEventListener('pageshow', async function (event) {
        if (!event.persisted || !ensureIdentity() || !AuthStorage.getToken()) return;
        // BFCache restores the old JavaScript heap. Validate the contract before
        // allowing its draft or card references to be submitted again.
        setBusy(true);
        try { await api('conversations/?limit=1'); }
        catch (error) {
            if (!refreshRequired && sameIdentity()) {
                restoreBlocked = true;
                conversationStatus.textContent = '暂时无法确认咨询版本，请刷新页面后继续。';
            }
        } finally { setBusy(false); }
    });

    function fillPreferences(values) {
        Object.keys(preferenceFields).forEach(function (field) {
            preferenceFields[field].value = (values[field] || []).join('，');
        });
    }

    async function updatePreferences(method) {
        var values = {};
        Object.keys(preferenceFields).forEach(function (field) {
            values[field] = preferenceFields[field].value.split(/[,，\n]/).map(function (term) { return term.trim(); }).filter(Boolean);
        });
        var buttons = preferenceForm.querySelectorAll('button');
        buttons.forEach(function (button) { button.disabled = true; });
        try {
            var result = await api('preferences/', method, method === 'DELETE' ? undefined : values);
            fillPreferences(result.preferences);
            preferenceStatus.textContent = method === 'DELETE' ? '长期偏好已清除。' : '长期偏好已保存。';
        } catch (error) { preferenceStatus.textContent = error.message; }
        finally { buttons.forEach(function (button) { button.disabled = false; }); }
    }
    preferenceForm.addEventListener('submit', function (event) { event.preventDefault(); updatePreferences('PUT'); });
    document.getElementById('bs-clear-preferences').addEventListener('click', function () { updatePreferences('DELETE'); });
    document.querySelectorAll('#bs-quick-prompts button').forEach(function (button) {
        button.addEventListener('click', function () { input.value = button.getAttribute('data-question') || ''; input.focus(); });
    });

    if (AuthStorage.getToken()) {
        setBusy(true);
        api('preferences/').then(function (result) { fillPreferences(result.preferences); })
            .catch(function (error) { preferenceStatus.textContent = error.message; })
            .then(function () { return restoreConversation(); })
            .catch(function (error) { addMessage(error.message, 'assistant'); })
            .finally(function () { setBusy(false); });
    }
    document.getElementById('currency-select').addEventListener('change', function () {
        messages.querySelectorAll('[data-base-price]').forEach(function (node) {
            node.textContent = shownMoney(node.dataset.basePrice, 'CNY') + ' · ' + node.dataset.category;
        });
        messages.querySelectorAll('.bs-bundles').forEach(function (node) { node.dispatchEvent(new Event('support-currency-change')); });
    });
    updateSession();
})();
