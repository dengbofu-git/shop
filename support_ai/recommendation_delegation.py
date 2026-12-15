"""Recognize complete, condition-free choices without dropping purchase facts."""
import re
import unicodedata


def delegated_choice(message, *, pending_purchase=False):
    """Extra conditions stay with the semantic planner, including negations.

    A short answer without a shopping verb only applies to a live pending
    purchase. Delegation does not authorize clearing earlier constraints.
    """
    text = unicodedata.normalize('NFKC', message).strip('。！!？?，, \t\r\n')
    explicit = re.fullmatch(
        r'(?:请|麻烦)?(?:你|您)?(?:就)?(?:直接|随便|帮我|替我|给我)'
        r'(?:推荐|挑选|选|挑)(?:一下)?(?:吧|就行|就好)?', text)
    implicit = re.fullmatch(r'都(?:可以|行)|(?:哪类|哪种|什么茶)都(?:可以|行)|不挑(?:茶类|品类)?', text)
    # "Choose for me" can also answer an order/object clarification. Only a
    # literal recommendation verb is a complete new shopping request by itself.
    return bool((explicit and ('推荐' in text or pending_purchase))
                or (pending_purchase and implicit))


def optional_category_resolved(purchase):
    """Absence of a category is optional; an invalid named category is not."""
    result = purchase.model_copy(deep=True)
    if not result.required.categories:
        result.missing_fields = [field for field in result.missing_fields if field != 'category']
        if not result.missing_fields:
            result.action = 'SEARCH'
    return result
