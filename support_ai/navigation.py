"""Finite, local business-page navigation. No business reads or model calls."""
import re
from typing import Literal

NavigationTarget = Literal['buyer_orders', 'buyer_products']
TARGETS = {'buyer_orders': '订单中心', 'buyer_products': '商品采购页'}
MORE = re.compile(r'(?:请)?(?:查看|显示|加载|看看|还有)?(?:下一页|更多|继续加载)(?:吗|呢)?[。！？!?\s]*')
CLAUSES = re.compile(r'[^，,。；;！？!?]+')
DENIAL = re.compile(r'不要|不用|无需|不必|不想|不需要|别|do not|don.t', re.I)
POSITIVE = re.compile(r'(?:但是|但|而是|不过|只要|只想|改为|改成)')
TASK_LINK = re.compile(r'并且|然后|同时|以及|接着|顺便|但是|不过|而是|并|再|但|'
                       r'和(?=(?:商品采购|订单中心|(?:请|帮我|给我)?(?:查|看|打开|进入|告诉|介绍|推荐|不要)))')
TARGET_TEXT = r'(?:订单中心|商品采购(?:页面|页|入口)?)'


def task_segments(message):
    """Exact source spans for coordinated predicates and page targets."""
    segments = []
    for clause in CLAUSES.finditer(message):
        start = clause.start()
        for link in TASK_LINK.finditer(clause[0]):
            end = clause.start() + link.start()
            text = message[start:end].strip()
            if text:
                segments.append((start + len(message[start:end]) - len(message[start:end].lstrip()), text))
            start = clause.start() + link.end()
        text = message[start:clause.end()].strip()
        if text:
            segments.append((start + len(message[start:clause.end()]) - len(message[start:clause.end()].lstrip()), text))
    return segments


def navigation_remainder(message, quotes):
    remainder = message
    for quote in dict.fromkeys(quotes):
        remainder = remainder.replace(quote, '', 1)
    remainder = TASK_LINK.sub('', remainder)
    return '，'.join(c.strip() for c in re.split(r'[，,。；;！？!?]', remainder)
                     if c.strip() and not re.fullmatch(r'(?:和|及|、|\s)+', c)
                     and not re.match(r'\s*(?:不要|不用|无需|不必|别)', c))


def navigation_mentions(message):
    """Return grounded (offset, clause, target) mentions, preserving both targets."""
    found = []
    for segment_at, clause in task_segments(message):
        patterns = [
            ('buyer_orders', r'订单中心|我的订单页面|(?:全部|所有|完整|更多)订单|订单.{0,5}(?:全部|完整|更多|下一页)|(?:全部|所有|完整|更多).{0,20}订单'),
            ('buyer_products', r'商品采购(?:页面|页|入口)?|(?:全部|所有|完整|更多)商品|商品.{0,5}(?:全部|完整|更多|下一页)')]
        for target, pattern in patterns:
            for match in re.finditer(pattern, clause):
                # Negation scopes across coordinated targets. Segmenting a
                # second target must not discard "不要" before the first one.
                prefix = re.split(r'[，,。；;！？!?]', message[:segment_at + match.start()])[-1]
                # A fresh affirmative predicate ends a negated proposition.
                scope = POSITIVE.split(prefix)[-1]
                if DENIAL.search(scope):
                    continue
                # "订单中心和商品采购页都不要打开" denies both preceding
                # targets. A later independent predicate starts a new scope.
                tail = message[segment_at + match.end():]
                if re.match(r'(?:\s*(?:和|及|以及|、)\s*' + TARGET_TEXT + r')*\s*'
                            r'(?:都|均)?(?:不要|不用|无需|不必|不想|不需要|别)(?:打开|查看|进入|显示|提供|给)', tail):
                    continue
                # "全部状态" belongs to the explicitly selected object.
                if target == 'buyer_orders' and not re.search(r'订单中心|订单页面', match[0]):
                    if re.search(r'ORDER_REF_|这(?:个|笔|单)|那(?:个|笔|单)|所选|当前|第[零一二两三四五六七八九十\d]+(?:笔|单|个订单)', clause):
                        continue
                if re.search(r'介绍|解释|说明|讲解', clause) and not re.search(r'入口|打开|进入|跳转|浏览|查看|看看', clause):
                    continue
                if target == 'buyer_products' and re.search(r'推荐|搭配|另[外一二两三四\d]', clause) and not re.search(r'入口|采购页|浏览|查看全部', clause):
                    continue
                found.append((segment_at + match.start(), clause, target))
    return sorted(found, key=lambda item: item[0])


def contextual_target(history):
    """Only the latest committed turn supplies focus; never revive older results."""
    domains = history[-1].get('result_domains', []) if history else []
    if domains == ['orders']:
        return 'buyer_orders'
    if domains == ['products']:
        return 'buyer_products'
    return None


def navigation_action(target):
    if target not in TARGETS:
        raise ValueError('Unknown navigation target')
    return {'type': 'navigate', 'target': target}


def navigation_data(target, request=''):
    action = navigation_action(target)
    answer = ('您可以进入订单中心查看完整订单。' if target == 'buyer_orders'
              else '您可以进入商品采购页浏览商品。')
    if target == 'buyer_orders' and re.search(r'\d{1,4}[年/月日-]|近.{0,3}天|今天|昨天|本月|上月|本周|上周|期间|日期', request):
        answer += '订单中心目前不支持创建日期筛选；您也可以在助手查询该期间最近最多三笔订单的摘要。'
    return {'answer': answer, 'actions': [action]}


def result_actions(results):
    """Attach shared entrances once, in task order, only to actual results."""
    actions = []
    for result in results:
        data = result['data']
        targets = [item['target'] for item in data.get('actions', [])
                   if isinstance(item, dict) and set(item) == {'type', 'target'}
                   and item.get('type') == 'navigate' and item.get('target') in TARGETS]
        if result['status'] in ('success', 'no_match'):
            if result['tool'] in ('recommend_products', 'recommend_bundle'):
                targets.append('buyer_products')
            if result['tool'] == 'get_order_status' and (
                    (data.get('query') or {}).get('selector', {}).get('type') == 'recent' or result['status'] == 'no_match'):
                targets.append('buyer_orders')
        for target in targets:
            action = navigation_action(target)
            if action not in actions:
                actions.append(action)
    return actions[:2]
