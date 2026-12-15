"""Conservative fidelity checks after the planner selects a new purchase task."""
import re
from decimal import Decimal

from .contracts import IntentEvidence, _value_supported
from .total_budget_intent import AMOUNT, CURRENCY


def _approximate_amount_without_lower_bound(purchase, message):
    """Remove only a same-amount floor inferred from one current approximation."""
    hard = purchase.required
    groups = [('price_min', 'price_max'), ('budget_min', 'budget_max')]
    supplied = [(low, high) for low, high in groups
                if getattr(hard, low) is not None or getattr(hard, high) is not None]
    if len(supplied) != 1:
        return None
    low, high = supplied[0]
    minimum, maximum = getattr(hard, low), getattr(hard, high)
    if minimum is None or maximum is None or Decimal(minimum) != Decimal(maximum):
        return None
    # A real floor, range, exact target, negation or other number must survive.
    # This intentionally fails closed on wording outside the narrow correction.
    if re.search(r'至少|最少|最低|下限|不低于|不少于|不小于|低于|以上|起|从|介于|区间|范围|'
                 r'正好|恰好|刚好|等于|必须|正负|误差|一分|分毫|不是|不要|不能|别|'
                 r'\bat\s+least\b|\bminimum\b|\bexact(?:ly)?\b|\bfrom\b|\bbetween\b|'
                 r'\bnot\b|\bno\b|\b(?:more|less)\s+than\b|\babove\b|\bbelow\b|[至到~～±-]',
                 message, re.I):
        return None
    amounts = list(re.finditer(r'(?<![\d.])' + AMOUNT + r'(?![\d.])', message))
    if len(amounts) != 1 or Decimal(amounts[0][0]) != Decimal(minimum):
        return None
    amount = amounts[0]
    prefix, suffix = message[:amount.start()], message[amount.end():]
    approximate_prefix = (r'(?:大概|大约|差不多|(?<![\u4e00-\u9fffA-Za-z])约|'
                          r'(?:总预算|预算|总价|单价|价格|金额)(?:是|为)?约|'
                          r'\baround\b|\bapproximately\b)\s*(?:' + CURRENCY + r')?\s*$')
    if not (re.search(approximate_prefix, prefix, re.I)
            or re.match(r'^\s*(?:' + CURRENCY + r')?\s*(?:左右|上下)', suffix, re.I)):
        return None
    for field in (low, high):
        proofs = [item for item in purchase.evidence if item.field == 'required.' + field]
        if not proofs or not all(
                item.source == 'CURRENT' and item.source_id is None and item.context_turn_id is None
                and item.quote in message and _value_supported(item.field, item.value, item.quote)
                and Decimal(item.value) == Decimal(minimum) for item in proofs):
            return None
    return 'required.' + low


def _package_word_is_not_a_product_count(purchase, message):
    """A bounded package request cannot establish a single-SKU constraint."""
    if purchase.required.composition != 'single':
        return False
    # Keep genuine counts and composition restrictions, including wording not
    # yet understood by the ordinary proof checker; never silently drop them.
    explicit = (r'单款|单品|多款|不同款|不同种|同一种|不要混|不混|不搭配|'
                r'(?:\d+|[一二两三四五六七八九十]+)\s*(?:款|种(?:茶|商品)?|个商品)|'
                r'只(?:要|选|买).{0,8}(?:商品|茶)')
    if re.search(explicit, message):
        return False
    # Accept a longer quote only when the entire utterance is also this known
    # request shape. Do not discard constraints outside the quoted substring,
    # or guess whether any unrecognised surrounding wording changes composition.
    package = r'(?:(?:一|1|这|那|整)\s*套|套餐|套装|组合装)'
    request = (r'(?:(?:请|给我|帮我)?(?:重新|再)?推荐)?\s*' + package
               + r'\s*(?:绿茶|红茶|白茶|乌龙茶|黄茶|黑茶|茶叶|茶)?'
               r'(?:[，,\s]*(?:总预算|总价)\s*(?:是|为)?\s*'
               r'(?:人民币|CNY|RMB|￥|¥)?\s*' + AMOUNT
               + r'\s*(?:元|块钱|块)?\s*(?:以内|以下|左右)?)?'
               r'[。！!？?\s]*')
    if re.fullmatch(request, message.strip()) is None:
        return False
    proofs = [item for item in purchase.evidence if item.field == 'required.composition']
    return bool(proofs) and all(
        item.value == 'single' and item.source == 'CURRENT' and item.source_id is None
        and item.context_turn_id is None and item.quote in message
        and re.fullmatch(request, item.quote.strip())
        for item in proofs)


def normalize_planned_defaults(purchase, message):
    """所有规划动作统一消除非用户事实的空值标记及默认预算上限。"""
    result = purchase.model_copy(deep=True)
    removable = set()
    hard = result.required
    inferred_floor = _approximate_amount_without_lower_bound(result, message)
    if inferred_floor is not None:
        setattr(hard, inferred_floor.split('.')[1], None)
        removable.add(inferred_floor)
    if _package_word_is_not_a_product_count(result, message):
        hard.composition = 'unspecified'
        removable.add('required.composition')
    if hard.budget_mode == 'cap' and not _value_supported('required.budget_mode', 'cap', message):
        proofs = [e for e in result.evidence if e.field == 'required.budget_mode']
        if all(e.source == 'CURRENT' and e.source_id is None and e.context_turn_id is None for e in proofs):
            hard.budget_mode = None
            removable.add('required.budget_mode')
    for field, marker in [('composition', 'unspecified'), ('quantity_policy', 'clarify'),
                          ('quantity_policy', 'automatic')]:
        if field == 'quantity_policy' and re.search(r'(?:不要|不允许|禁止|不用|不想).{0,4}(?:自动|配量)', message):
            continue
        if getattr(hard, field) == marker:
            proofs = [e for e in result.evidence if e.field == 'required.' + field]
            if all(e.source == 'CURRENT' and e.source_id is None and e.context_turn_id is None for e in proofs):
                removable.add('required.' + field)
    result.evidence = [e for e in result.evidence if e.field not in removable]
    return result


def reconcile_initial_purchase(purchase, message):
    """Keep explicit money without guessing scope, changing tasks or prior state."""
    result = purchase.model_copy(deep=True)
    hard = result.required
    # Do not normalize away forged or stale ownership evidence. The ordinary
    # provenance validator must still reject it before any query.
    if any(item.source != 'CURRENT' or item.source_id is not None or item.context_turn_id is not None
           for item in result.evidence):
        return result
    # Generic tea is the shop's scope, not a concrete catalog classification.
    hard.categories = [term for term in hard.categories if term not in ('茶', '茶叶')]
    result.evidence = [item for item in result.evidence
                       if not (item.field == 'required.categories' and item.value in ('茶', '茶叶'))]
    # cap is already the default ceiling policy. A model's optional default
    # must not masquerade as an additional explicitly sourced buyer condition.
    if hard.budget_mode == 'cap' and not _value_supported('required.budget_mode', 'cap', message):
        hard.budget_mode = None
        result.evidence = [item for item in result.evidence if item.field != 'required.budget_mode']
    amounts = (hard.price_min, hard.price_max, hard.budget_min, hard.budget_max)
    if any(value is not None for value in amounts):
        return result
    # Only repair an omitted, single positive monetary mention after intent
    # selection, with no other number, comparison, past price or per-item assertion.
    # Other wording remains with the planner; never turn it into a broad query.
    found = list(re.finditer(r'(?<![\d.])(?P<amount>' + AMOUNT + r')\s*(?P<unit>块钱|块|元钱|元)(?!茶饼|茶砖)', message))
    if not found:
        return result
    if (len(found) != 1 or len(re.findall(r'\d+(?:\.\d+)?', message)) != 1
            or re.search(r'以前|原价|之前|上次|退款|不要|不是|高于|低于|超过|至少|以上|以下|以内|至|到|每|单价', message)):
        result.action = 'CLARIFY'
        result.missing_fields = list(dict.fromkeys(result.missing_fields + ['budget_amount']))
        return result
    amount = found[0]
    if Decimal(amount['amount']) <= 0 or hard.currency not in (None, 'CNY'):
        result.action = 'CLARIFY'
        result.missing_fields = list(dict.fromkeys(result.missing_fields + ['budget_amount']))
        return result
    hard.price_max, hard.price_basis = amount['amount'], 'unknown'
    hard.currency = 'CNY'
    result.evidence = [item for item in result.evidence
                       if item.field not in ('required.price_basis', 'required.currency')]
    result.evidence.extend([
        IntentEvidence(field='required.price_max', value=amount['amount'], source='CURRENT', quote=amount['amount']),
        IntentEvidence(field='required.currency', value='CNY', source='CURRENT', quote=amount['unit']),
    ])
    result.action = 'CLARIFY'
    result.missing_fields = list(dict.fromkeys(result.missing_fields + ['budget_scope']))
    return result
