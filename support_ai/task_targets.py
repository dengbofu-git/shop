"""Conservative guards for explicit mutations of existing recommendation tasks.

This is not a general intent classifier. It only recognizes bounded, literal
task references and positive change/cancel clauses. Ellipses, unnamed targets
and other natural-language constructions remain the semantic planner's job.
"""
import re


TASK_TARGET_QUESTION = '一次可以调整一项推荐，请先选择这次要处理哪一套。'
_QUOTES = {'“': '”', '「': '」', '『': '』', '"': '"', '‘': '’'}
_CONNECTORS = ('同时', '并且', '然后', '另外', '但是', '不过', '而是', '以及', '还有', '但', '并')
_MUTATION = re.compile(r'取消|撤销|删除|作废|放弃|修改|调整|更换|替换|重设|重置|'
                       r'增加|减少|提高|降低|设为|设成|改成|改为|改到|改至|改一下|'
                       r'换成|换为|换到|调成|调为|调到|调至|改(?=\s*\d)')
_LEADING_OBJECT = re.compile(r'取消|撤销|删除|作废|放弃|修改|调整|更换|替换|重设|重置|'
                             r'增加|减少|提高|降低')
_NEGATION = re.compile(r'不要|不用|无需|不必|不想|不需要|不允许|不能|不许|不再|不打算|'
                       r'(?<!分)别|勿|并非|不是')


def _clauses(message):
    """Split explicit conjunctions, preserving punctuation inside quoted titles."""
    start, index, closing = 0, 0, None
    while index < len(message):
        char = message[index]
        if closing is not None:
            if char == closing:
                closing = None
        elif char in _QUOTES:
            closing = _QUOTES[char]
        else:
            separator = next((word for word in _CONNECTORS if message.startswith(word, index)), None)
            if char in '，,。；;！？!?\n' or separator:
                if message[start:index].strip():
                    yield message[start:index]
                index += len(separator) if separator else 1
                start = index
                continue
        index += 1
    if message[start:].strip():
        yield message[start:]


def _reference_patterns(directory):
    patterns = {}
    for row in directory[:5]:
        if not isinstance(row, dict) or row.get('status') not in ('pending', 'completed'):
            continue
        ref = row.get('ref')
        if not isinstance(ref, str) or re.fullmatch(r'T[1-5]', ref) is None:
            continue
        title = row.get('title')
        if isinstance(title, str) and 2 <= len(title) <= 80:
            patterns.setdefault((re.escape(title), True), set()).add(ref)
        conditions = row.get('conditions') or {}
        categories = conditions.get('categories', []) if isinstance(conditions, dict) else []
        for category in categories[:5] if isinstance(categories, list) else []:
            if not isinstance(category, str) or not 2 <= len(category) <= 40:
                continue
            name = re.escape(category)
            # A bare product category can be a replacement value. Require a
            # task marker before using it as an existing task's literal alias.
            suffix = name + r'(?:的)?\s*(?:(?:之前|刚才|原来)?[那这](?:一)?[套项]|任务|方案|推荐|需求)'
            prefix = r'(?:之前|刚才|原来)?[那这](?:一)?[套项](?:的)?\s*' + name
            for pattern in (suffix, prefix):
                patterns.setdefault((pattern, False), set()).add(ref)
    return [(re.compile(pattern), refs, title) for (pattern, title), refs in patterns.items()]


def _quoted_positions(clause):
    protected, closing = set(), None
    for index, char in enumerate(clause):
        if closing is not None:
            protected.add(index)
            if char == closing:
                closing = None
        elif char in _QUOTES:
            protected.add(index)
            closing = _QUOTES[char]
    return protected


def task_target_clarification(message, directory):
    """Return a fixed clarification for explicit multiple/ambiguous targets.

    The application supplies its owned, at-most-five-entry task directory.
    Supported references are exact titles or category-plus-task markers, in
    clauses separated by punctuation or an explicit conjunction. A replacement
    after "改成/换成" is never treated as another task target. Preserve/unchanged
    clauses and negated mutations do not count. No state is read or written.
    """
    if not isinstance(message, str) or len(message) > 1000 or not isinstance(directory, list):
        return None
    patterns = _reference_patterns(directory)
    targets = set()
    for clause in _clauses(message):
        matches = [(match.start(), match.end(), refs, title)
                   for pattern, refs, title in patterns for match in pattern.finditer(clause)]
        # An exact title wins over a generic category alias contained in it.
        # Otherwise two red-tea tasks could make a uniquely quoted title look
        # ambiguous merely because the title contains "红茶推荐".
        references = [(start, end, refs) for start, end, refs, title in matches
                      if not any(other_title and other_start <= start and end <= other_end
                                 and (other_end - other_start > end - start or not title)
                                 for other_start, other_end, _, other_title in matches)]
        if not references:
            continue
        protected = _quoted_positions(clause)
        for mutation in _MUTATION.finditer(clause):
            if mutation.start() in protected or any(start <= mutation.start() < end for start, end, _ in references):
                continue
            prefix = list(clause[:mutation.start()])
            for start, end, _ in references:
                for index in range(start, min(end, len(prefix))):
                    prefix[index] = ' '
            if _NEGATION.search(''.join(prefix)):
                break
            selected = [refs for _, end, refs in references if end <= mutation.start()]
            if not selected and _LEADING_OBJECT.fullmatch(mutation[0]):
                selected = [refs for start, _, refs in references if start >= mutation.end()]
            for refs in selected:
                if len(refs) > 1:
                    return TASK_TARGET_QUESTION
                targets.update(refs)
            if len(targets) > 1:
                return TASK_TARGET_QUESTION
            # Only unambiguous explicit clauses qualify; do not infer another
            # target from a destination or a later unsegmented construction.
            break
    return None
