"""Validate a planner's temporary task references before merging purchase facts."""
from .planning import IntentRequest
from .contracts import RecommendationIntent


class TaskBindingError(ValueError):
    """A proposed task operation failed server-owned binding validation."""


class TaskControlConflict(TaskBindingError):
    """Only an inconsistent action/operation pair permits one planner correction."""
    MESSAGES = {
        'create_requires_new_action': 'A new task requires a new-request action',
        'use_requires_continuation_action': 'Continuing a task requires a continuation action',
        'cancel_requires_cancel_action': 'Cancelling a task requires a cancellation action',
    }

    def __init__(self, code, *, task_id=None):
        self.code = code
        self.operation = code.split('_', 1)[0]
        self.task_id = task_id
        super().__init__(self.MESSAGES[code])


def task_prompt(context):
    return {
        'current_ref': context.current_ref,
        'directory': context.directory,
        'truncated': bool(getattr(context, 'directory_truncated', False)),
        'current_unavailable': bool(context.active_task_id and not context.current_ref),
    }


def selection_plan(context, message):
    """Only the interface's exact control text is a model-free task switch."""
    if not context.selection or message.strip() != '切换推荐任务':
        return None
    from .semantic_planning import SemanticPlan
    binding = context.bind('use', context.current_ref)
    confirmation = _confirmation(context, context.current_ref)
    plan = SemanticPlan(action='follow_up', task_action='use', target_task_ref=context.current_ref,
        standalone_question=message, requests=[IntentRequest(kind='clarification', quote=message,
        clarification_question=confirmation)], clarification_question=confirmation)
    return plan, 'rules', binding.state


def _confirmation(context, ref, *, cancelled=False):
    selected = ref or context.current_ref
    row = next((item for item in context.directory if item.get('ref') == selected), {})
    title = row.get('title') or '这项推荐'
    return '已取消“{}”。'.format(title) if cancelled else '已回到“{}”，您可以继续调整条件。'.format(title)


def bind_model_plan(plan, context, message):
    """Return owned state and source history, plus whether this is a control reply."""
    if any(request.quote not in message for request in plan.requests):
        raise TaskBindingError('Task request must quote the current message')
    operation = plan.task_action
    has_purchase = plan.purchase is not None
    recommendations = [request for request in plan.requests if request.kind == 'recommendation']
    if len(recommendations) > 1:
        question = '一次可以调整一项推荐，请先选择这次要处理哪一套。'
        plan.action = 'clarify'
        plan.task_action = 'clarify'
        plan.target_task_ref = None
        plan.purchase = None
        plan.clear_fields = []
        plan.result_reference = None
        plan.source_turn_ids = []
        plan.standalone_question = message
        plan.needs_clarification = True
        plan.clarification_question = question
        plan.requests = [IntentRequest(kind='clarification', quote=message, clarification_question=question)]
        context.bind('clarify')
        return context.active_state, [], False
    if operation in ('none', 'clarify', 'create') and plan.target_task_ref is not None:
        raise TaskBindingError('This task operation cannot name an existing target')
    if operation == 'none':
        if has_purchase or recommendations or plan.clear_fields or plan.action == 'cancel':
            raise TaskBindingError('Recommendation changes require a task binding')
        context.bind('none')
        return context.active_state, [], False
    if operation == 'clarify':
        if not plan.needs_clarification or not plan.clarification_question.strip() or has_purchase or plan.clear_fields:
            raise TaskBindingError('An ambiguous task requires an explicit clarification')
        context.bind('clarify')
        return context.active_state, [], False
    if operation == 'create':
        if not has_purchase or not recommendations or plan.clear_fields:
            raise TaskBindingError('A new task requires a new purchase request')
        if plan.action not in ('new_request', 'clarify'):
            raise TaskControlConflict('create_requires_new_action')
        binding = context.bind('create')
        return binding.state, [], False
    if operation == 'cancel':
        if has_purchase or plan.clear_fields or any(request.kind != 'clarification' for request in plan.requests):
            raise TaskBindingError('Cancellation cannot silently discard other requests')
        binding = context.bind('cancel', plan.target_task_ref)
        if plan.action != 'cancel':
            raise TaskControlConflict('cancel_requires_cancel_action', task_id=binding.id)
        plan.clarification_question = _confirmation(context, plan.target_task_ref, cancelled=True)
        return binding.state, binding.history, True
    # Identity, lifecycle and source checks must fail before a repairable enum
    # conflict; a bad reference never buys another attempt at a different task.
    binding = context.bind('use', plan.target_task_ref)
    if plan.action not in ('supplement', 'modify', 'follow_up', 'clarify'):
        raise TaskControlConflict('use_requires_continuation_action', task_id=binding.id)
    if (not has_purchase and plan.action == 'follow_up' and len(recommendations) == 1
            and len(plan.requests) == 1 and not plan.clear_fields and plan.result_reference is None
            and recommendations[0].limit is None and binding.state.purchase is not None):
        # A pure rerun carries no new buyer facts. The ordinary merge below
        # deep-copies and revalidates the selected task's saved conditions.
        plan.purchase = RecommendationIntent(action='SEARCH')
        has_purchase = True
    if not has_purchase and plan.action == 'follow_up' and not recommendations:
        reads = {'product_details', 'recommendation_explanation'}
        if (plan.result_reference is not None and not plan.clear_fields
                and any(request.kind in reads for request in plan.requests)
                and all(request.kind in reads | {'question_answering', 'after_sales', 'navigation', 'clarification'}
                        for request in plan.requests)):
            # Reading a saved product is not a pure focus switch. Its owned
            # source/result/position still pass the planner's normal checks.
            return binding.state, binding.history, False
        if plan.result_reference is not None or plan.clear_fields:
            raise TaskBindingError('A task switch cannot also change a product reference or conditions')
        confirmation = _confirmation(context, plan.target_task_ref)
        independent = [request for request in plan.requests if request.kind != 'clarification']
        plan.requests = independent + [IntentRequest(kind='clarification', quote=message,
                                                     clarification_question=confirmation)]
        plan.needs_clarification = False
        plan.clarification_question = confirmation
        return binding.state, binding.history, True
    if not has_purchase or not recommendations:
        raise TaskBindingError('A task update requires purchase conditions')
    if plan.action == 'follow_up':
        # Re-running a chosen task uses its conditions, even with no new slots.
        plan.action = 'modify'
    elif plan.action == 'clarify':
        plan.action = 'supplement'
    return binding.state, binding.history, False


def bind_rule_plan(plan, context):
    """Rules may select only the already trusted current task or a fresh task."""
    if plan.action == 'cancel':
        if context.current_ref is None:
            context.bind('none')
            plan.task_action = 'none'
            plan.action = 'follow_up'
            plan.clarification_question = '目前没有正在处理的推荐。'
        else:
            context.bind('cancel', context.current_ref)
            plan.task_action = 'cancel'
            plan.target_task_ref = context.current_ref
            plan.clarification_question = _confirmation(context, context.current_ref, cancelled=True)
        return
    if plan.purchase is not None:
        continuing = plan.action in ('supplement', 'modify')
        context.bind('use' if continuing else 'create', context.current_ref if continuing else None)
        plan.task_action = 'use' if continuing else 'create'
        plan.target_task_ref = context.current_ref if continuing else None
        return
    context.bind('none')
    plan.task_action = 'none'
