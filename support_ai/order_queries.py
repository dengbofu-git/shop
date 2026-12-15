"""Application-owned, read-only order tool. Private identity never enters plans."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Optional

from django.utils import timezone
from pydantic import ValidationError
from zoneinfo import ZoneInfo

from orders.models import OrderInfo, STATUS_CHOICES, TRIAL_STATUS_CHOICES, PRESALE_STATUS_CHOICES
from orders.support_links import support_order_reference
from users.models import UserProfile

from .context import HISTORY_HOURS
from .models import SupportConversation
from .order_contracts import REFERENCES, OrderQuery, OrderQueryResult, validate_order_query


ORDER_TIMEZONE = ZoneInfo('Asia/Shanghai')


@dataclass
class OrderQueryContext:
    owner_id: Optional[int] = field(default=None, repr=False)
    conversation_id: object = field(default=None, repr=False)
    references: dict = field(default_factory=dict, repr=False)
    active_order_id: str = field(default='', repr=False)
    active_order_at: object = field(default=None, repr=False)
    binding_changed: bool = field(default=False, init=False)
    selected_order_id: str = field(default='', init=False, repr=False)
    not_queryable: bool = field(default=False, init=False)
    conversation_missing: bool = field(default=False, init=False)
    navigation_tokens: dict = field(default_factory=dict, init=False, repr=False)
    pending_order_page: object = field(default=None, init=False, repr=False)


def attach_order_links(response, context):
    """HTTP-only projection, after model execution and tracing have finished."""
    result = response.get('order_result')
    if response.get('compliance_blocked') or not result or result.get('status') != 'success':
        return response
    orders = []
    for order in result.get('orders') or []:
        item = dict(order)
        token = context.navigation_tokens.get(order.get('reference'))
        if token:
            item['detail_url'] = '/buyer_orders.html#support-order=' + token
        orders.append(item)
    return dict(response, order_result=dict(result, orders=orders))


def _result(status, answer, orders=None, queried_at=None, **metadata):
    return OrderQueryResult.model_validate({'status': status,
        'data': {'answer': answer, 'orders': orders or [], 'queried_at': queried_at,
                 'returned_count': len(orders or []), **metadata}}).model_dump()


def _invalid_reference(context, message):
    context.pending_order_page = {'ids': []}
    context.binding_changed, context.selected_order_id = True, ''
    return _result('needs_clarification', message)


def binding_for_commit(owner_id, order_id):
    """Recheck a successful tool selection before persisting its private binding."""
    if order_id and OrderInfo.objects.filter(pk=order_id, user_profile_id=owner_id, buyer_hidden=False).exists():
        return order_id
    return ''


def _project(row, label):
    kind = row['order_type']
    status = (row['trialorder__status'] if kind == 'trial' else
              row['presaleorder__status'] if kind == 'presale' else row['status'])
    choices = {'standard': STATUS_CHOICES, 'trial': TRIAL_STATUS_CHOICES, 'presale': PRESALE_STATUS_CHOICES}
    status_text = dict(choices.get(kind, ())).get(status, '状态暂无法确认')
    paid = {'standard': (2, 3, 4), 'trial': (2, 3, 4, 5), 'presale': (4, 5, 6)}
    unshipped = {'standard': (1, 2), 'trial': (1, 2), 'presale': (1, 2, 3, 4)}
    shipped = {'standard': (3, 4), 'trial': (3, 4, 5), 'presale': (5, 6)}
    payment = 'unknown'
    if status in paid.get(kind, ()):
        payment = 'paid'
    elif status == 1 and kind in choices:
        payment = 'unpaid'
    elif kind == 'presale' and status in (2, 3):
        payment = 'deposit_paid' if status == 2 else 'balance_due'
    shipping = ('not_shipped' if status in unshipped.get(kind, ()) else
                'shipped' if status in shipped.get(kind, ()) else 'unknown')
    return {'reference': label, 'order_status': status_text,
            'payment_status': payment, 'shipping_status': shipping,
            'created_date': timezone.localtime(row['created_time'], ORDER_TIMEZONE).date().isoformat()}


def query_orders(query, context, request):
    """Only invoked by get_order_status after the server selects the fixed tool."""
    if isinstance(context, OrderQueryContext):
        context.navigation_tokens = {}
    if not isinstance(context, OrderQueryContext) or type(context.owner_id) is not int:
        return _result('needs_clarification', '请先绑定并登录买家账号后查询本人订单。')
    user = UserProfile.objects.filter(pk=context.owner_id, is_active=True).first()
    if user is None or not user.is_customer():
        return _result('needs_clarification', '登录状态或买家权限已变化，请重新登录。')
    if context.references and set(REFERENCES.findall(request)) != set(context.references):
        return _result('needs_clarification', '本轮订单引用未完整保留，请一次明确提供一个订单号。')
    try:
        query = validate_order_query(query, request)
    except ValidationError:
        return _result('needs_clarification', '订单查询参数无效，请明确要查询的订单和状态。')
    except ValueError as exc:
        return _result('needs_clarification', str(exc))
    bound_id, bound_at = context.active_order_id, context.active_order_at
    if context.conversation_id:
        conversation = SupportConversation.objects.filter(pk=context.conversation_id, user_id=user.pk).first()
        if conversation is None:
            context.conversation_missing = True
            return _result('error', '咨询不存在或已删除，请开始新对话。')
        bound_id, bound_at = conversation.active_order_id, conversation.active_order_at
    selector = query.selector
    selected_id = ''
    if selector.type == 'explicit':
        selected_id = context.references.get(selector.reference, '')
        if not selected_id:
            return _result('needs_clarification', '订单引用已失效，请重新提供订单号。')
    elif selector.type == 'selected':
        if not bound_id or bound_at is None or bound_at < timezone.now() - timedelta(hours=HISTORY_HOURS):
            from .order_page import load
            page = load(user.pk, context.conversation_id)
            if not page or len(page['ids']) != 1:
                return _invalid_reference(context, '当前没有唯一有效的所选订单，请明确当前展示序号或重新查询。')
            selected_id = page['ids'][0]
        else:
            selected_id = bound_id
    elif selector.type == 'position':
        from .order_page import load
        page = load(user.pk, context.conversation_id)
        if not page or selector.position > len(page['ids']):
            return _invalid_reference(context, '当前展示订单序号已失效或不明确，请重新查询订单列表。')
        selected_id = page['ids'][selector.position-1]
    orders = OrderInfo.objects.filter(user_profile_id=user.pk, buyer_hidden=False)
    if selected_id:
        orders = orders.filter(pk=selected_id)
    period = query.filters.created_date
    if period:
        start = datetime.combine(date.fromisoformat(period.start), time.min, tzinfo=ORDER_TIMEZONE)
        end = datetime.combine(date.fromisoformat(period.end) + timedelta(days=1), time.min, tzinfo=ORDER_TIMEZONE)
        orders = orders.filter(created_time__gte=start, created_time__lt=end)
    limit = 3 if selector.type == 'recent' else 1
    # Select at most the displayed items. No count, cursor, offset or extra row.
    rows = list(orders.order_by('-created_time', '-order_id').values(
        'order_id', 'order_type', 'status', 'created_time',
        'trialorder__status', 'presaleorder__status')[:limit])
    metadata = {'query': query.model_dump()}
    queried_at = timezone.now().isoformat()
    if not rows:
        context.not_queryable = selector.type == 'explicit'
        if selector.type == 'explicit':
            return _result('no_match', '未找到可查询的订单。', queried_at=queried_at, **metadata)
        if selected_id and not OrderInfo.objects.filter(
                pk=selected_id, user_profile_id=user.pk, buyer_hidden=False).exists():
            return _invalid_reference(context, '该引用对应的订单当前不可查询，请重新查询订单列表。')
        context.pending_order_page = {'ids': []}
        context.binding_changed, context.selected_order_id = True, ''
        return _result('no_match', '未找到此创建日期范围内可访问的匹配订单。',
                       queried_at=queried_at, **metadata)
    context.pending_order_page = {'ids': [row['order_id'] for row in rows]}
    data = [_project(row, '近期订单{}'.format(i + 1) if selector.type == 'recent' else '当前所选订单')
            for i, row in enumerate(rows)]
    labels = {'paid': '已付款', 'unpaid': '待付款', 'deposit_paid': '已付定金', 'balance_due': '待付尾款',
              'not_shipped': '尚未发货', 'shipped': '已发货', 'unknown': '暂无法确认'}
    lines = ['创建日期：{} 至 {}（北京时间，含首尾日期）。'.format(period.start, period.end)] if period else []
    for order in data:
        detail = order['order_status']
        if query.topic != 'order_status':
            detail += '；{}：{}'.format('付款状态' if query.topic == 'payment_status' else '发货状态', labels[order[query.topic]])
        lines.append('{}（{}）：{}。'.format(order['reference'], order['created_date'], detail))
    if selector.type == 'recent':
        lines.append('以上展示该范围内最近的{}笔订单；完整浏览请进入订单中心。'.format(len(data)))
    if query.topic == 'payment_status':
        lines.append('付款状态依据订单业务状态解释，不代表独立的支付到账核验。')
    lines.append('订单状态以订单详情为准。')
    result = _result('success', '\n'.join(lines), data, queried_at, **metadata)
    context.navigation_tokens = {item['reference']: support_order_reference(user.pk, row['order_id'])
                                 for item, row in zip(data, rows)}
    context.binding_changed = True
    context.selected_order_id = rows[0]['order_id'] if selector.type != 'recent' else ''
    return result
