"""Task identity, binding-before-merge and source isolation without provider calls."""
from datetime import timedelta
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from django.utils import timezone
from langchain_core.runnables import Runnable, RunnableLambda
from pydantic import ValidationError

from .contracts import RecommendationIntent
from .semantic_planning import DialogueState, SemanticPlan, plan_turn, response_state
from .task_binding import TaskBindingError
from .task_repository import TaskContext, TaskRecord


class PlanningModel(Runnable):
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def with_structured_output(self, schema):
        if schema is not SemanticPlan:
            raise AssertionError('Unexpected extra model call')

        def invoke(prompt):
            self.calls.append(prompt.to_messages())
            return self.payload
        return RunnableLambda(invoke)

    def invoke(self, input, config=None, **kwargs):
        raise AssertionError('No free-form model calls')


class TaskBindingTests(TestCase):
    def test_expired_focus_short_reply_requires_reconfirmation_without_broadening(self):
        from .task_repository import TaskEvidenceUnavailable
        context = TaskContext(user_id=1, active_task_id=uuid4())
        for message in ('400元', '总的', '预算改成400元'):
            with self.subTest(message=message), self.assertRaises(TaskEvidenceUnavailable):
                plan_turn(PlanningModel({}), message, [], None, task_context=context)
        plan, _, _ = plan_turn(None, '推荐白茶', [], None, task_context=context)
        self.assertEqual(plan.purchase.required.categories, ['白茶'])

    def record(self, category, amount, turn_id):
        message = '推荐{}，每盒不超过{}元'.format(category, amount)
        purchase = RecommendationIntent(action='SEARCH', required={
            'categories': [category], 'price_max': str(amount), 'price_basis': 'unit', 'currency': 'CNY'}, evidence=[
                {'field': 'required.' + field, 'value': value, 'source': 'CONTEXT', 'source_id': turn_id, 'quote': quote}
                for field, value, quote in [('categories', category, category), ('price_max', str(amount), str(amount) + '元'),
                                            ('price_basis', 'unit', '每盒'), ('currency', 'CNY', '元')]])
        task_id = uuid4()
        state = DialogueState(version='2.0', task_id=str(task_id), task_revision=3, status='completed',
                              task='recommendation', request=message, purchase=purchase, limit=2)
        history = [{'turn_id': turn_id, 'user_text': message, 'assistant_text': '已推荐。',
                    'dialogue_state': state.model_dump()}]
        return TaskRecord(state=state, id=task_id, revision=3, expires_at=timezone.now() + timedelta(hours=1),
                          title=category + '推荐', user_id=1, conversation_id=uuid4(), _history=history)

    def context(self):
        red = self.record('红茶', 300, 'old-red')
        white = self.record('白茶', 800, 'recent-white')
        red.conversation_id = white.conversation_id
        return TaskContext(user_id=1, conversation_id=white.conversation_id, conversation_revision=9,
            records={'T1': red, 'T2': white}, current_ref='T2', active_task_id=white.id,
            active_state=white.state, directory=[
                {'ref': 'T1', 'title': red.title, 'status': 'completed'},
                {'ref': 'T2', 'title': white.title, 'status': 'completed'}])

    def proposal(self, message, *, task_action='use', ref='T1', action='modify', purchase=None):
        return {'action': action, 'task_action': task_action, 'target_task_ref': ref,
                'standalone_question': message, 'requests': [{'kind': 'recommendation', 'quote': message}],
                'purchase': purchase or {'action': 'SEARCH'}}

    def test_v2_identity_and_idle_invariants(self):
        task_id = str(uuid4())
        for invalid in [
            {'task_id': task_id},
            {'version': '2.0', 'status': 'completed', 'task': 'recommendation'},
            {'version': '2.0', 'task_id': task_id, 'task_revision': 1},
            {'version': '2.0', 'purchase': {'action': 'SEARCH'}},
            {'version': '2.0', 'status': 'completed', 'task': 'after_sales', 'task_id': task_id, 'task_revision': 1},
            {'version': '2.0', 'status': 'completed', 'task': 'recommendation', 'task_id': 'T1', 'task_revision': 1},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                DialogueState.model_validate(invalid)
        for revision in (0, True, '1'):
            with self.subTest(revision=revision), self.assertRaises(ValidationError):
                DialogueState(version='2.0', status='completed', task='recommendation',
                              task_id=task_id, task_revision=revision)
        self.assertEqual(DialogueState(version='2.0').status, 'idle')
        self.assertEqual(DialogueState().version, '1.0')

    def test_old_target_binds_before_merge_even_outside_recent_history(self):
        ctx = self.context()
        message = '回到红茶那套，预算改成400元'
        model = PlanningModel(self.proposal(message, purchase={'action': 'SEARCH', 'required': {'price_max': '400'},
            'evidence': [{'field': 'required.price_max', 'value': '400', 'source': 'CURRENT', 'quote': '400元'}]}))
        plan, source, previous = plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)
        self.assertEqual(source, 'model')
        self.assertEqual(ctx.binding.id, ctx.records['T1'].id)
        self.assertEqual(plan.purchase.required.categories, ['红茶'])
        self.assertEqual(plan.purchase.required.price_max, '400.00')
        self.assertEqual(ctx.records['T2'].state.purchase.required.price_max, '800.00')
        self.assertEqual([turn['turn_id'] for turn in ctx.evidence_history], ['old-red'])
        self.assertEqual(len(model.calls), 1)
        prompt = model.calls[0][-1].content
        self.assertIn('T1', prompt)
        self.assertNotIn(str(ctx.records['T1'].id), prompt)
        saved = response_state(plan, {}, previous)
        self.assertEqual(saved['version'], '2.0')
        self.assertEqual(saved['task_id'], str(ctx.records['T1'].id))
        self.assertEqual(saved['request'], ctx.records['T1'].state.request)

    def test_selected_task_cannot_borrow_other_task_source(self):
        ctx = self.context()
        ctx.records['T1'].state.purchase.evidence[0].source_id = 'recent-white'
        message = '回到红茶那套，预算改成400元'
        model = PlanningModel(self.proposal(message))
        with self.assertRaises(TaskBindingError):
            plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)

    def test_new_same_type_task_does_not_inherit_active_budget(self):
        ctx = self.context()
        message = '另外推荐红茶'
        model = PlanningModel(self.proposal(message, task_action='create', ref=None, action='new_request',
            purchase={'action': 'SEARCH', 'required': {'categories': ['红茶']}, 'evidence': [
                {'field': 'required.categories', 'value': '红茶', 'source': 'CURRENT', 'quote': '红茶'}]}))
        plan, _, _ = plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)
        self.assertEqual(ctx.binding.operation, 'create')
        self.assertIsNone(plan.purchase.required.price_max)
        self.assertNotIn(ctx.binding.id, [record.id for record in ctx.records.values()])
        self.assertEqual(ctx.records['T2'].state.purchase.required.categories, ['白茶'])

    def test_ambiguous_simple_new_category_uses_joint_planner(self):
        ctx = self.context()
        message = '推荐红茶'
        model = PlanningModel({'action': 'clarify', 'task_action': 'clarify', 'standalone_question': message,
            'requests': [{'kind': 'clarification', 'quote': message}], 'needs_clarification': True,
            'clarification_question': '是在原方案中换成红茶，还是另选一套？'})
        plan, _, _ = plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)
        self.assertEqual(plan.task_action, 'clarify')
        self.assertIsNone(ctx.binding)
        self.assertEqual(len(model.calls), 1)

    def test_pure_switch_confirms_without_product_query(self):
        ctx = self.context()
        message = '回到红茶那套'
        model = PlanningModel({'action': 'follow_up', 'task_action': 'use', 'target_task_ref': 'T1',
            'standalone_question': message, 'requests': [{'kind': 'clarification', 'quote': message}]})
        plan, _, previous = plan_turn(model, message, [], None, task_context=ctx)
        self.assertEqual(ctx.binding.id, ctx.records['T1'].id)
        self.assertEqual([request.kind for request in plan.requests], ['clarification'])
        self.assertIn('已回到', plan.requests[0].clarification_question)
        self.assertFalse(plan.needs_clarification)
        self.assertEqual(response_state(plan, {}, previous), previous.model_dump())

    def test_rerunning_selected_task_preserves_its_filters_and_result_count(self):
        ctx = self.context()
        message = '红茶那套再推荐一次'
        model = PlanningModel(self.proposal(message, action='follow_up'))
        plan, _, previous = plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)
        self.assertEqual(plan.action, 'modify')
        self.assertEqual(plan.purchase.required.categories, ['红茶'])
        self.assertEqual(plan.purchase.required.price_max, '300.00')
        self.assertEqual(response_state(plan, {}, previous)['limit'], 2)

    def test_interface_selection_is_exact_and_does_not_spend_a_model_call(self):
        ctx = self.context()
        ctx.selection = {'task_id': str(ctx.records['T1'].id), 'expected_revision': 3}
        ctx.current_ref = 'T1'
        ctx.active_state = ctx.records['T1'].state
        model = PlanningModel(None)
        plan, source, previous = plan_turn(model, '切换推荐任务', [], None, task_context=ctx)
        self.assertEqual(source, 'rules')
        self.assertEqual(plan.task_action, 'use')
        self.assertEqual(ctx.binding.id, ctx.records['T1'].id)
        self.assertEqual(response_state(plan, {}, previous), previous.model_dump())
        self.assertFalse(model.calls)
        message = '切换推荐任务，预算改成400元'
        model = PlanningModel(self.proposal(message, purchase={'action': 'SEARCH', 'required': {'price_max': '400'},
            'evidence': [{'field': 'required.price_max', 'value': '400', 'source': 'CURRENT', 'quote': '400元'}]}))
        plan, _, _ = plan_turn(model, message, [], None, task_context=ctx)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(plan.purchase.required.price_max, '400.00')

    def test_unrelated_knowledge_and_navigation_preserve_focus(self):
        for message in ('介绍红茶和白茶的区别', '查看全部商品'):
            ctx = self.context()
            model = PlanningModel(None)
            plan, _, previous = plan_turn(model, message, ctx.records['T2'].history, None, task_context=ctx)
            self.assertEqual(plan.task_action, 'none')
            self.assertIsNone(ctx.binding)
            self.assertEqual(response_state(plan, {}, previous)['task_id'], str(ctx.records['T2'].id))
            self.assertFalse(model.calls)

    def test_unrelated_or_fresh_request_does_not_load_old_condition_sources(self):
        for message in ('介绍红茶和白茶的区别', '另外推荐红茶'):
            ctx = self.context()
            ctx.records['T2']._history = None
            payload = self.proposal(message, task_action='create', ref=None, action='new_request',
                purchase={'action': 'SEARCH', 'required': {'categories': ['红茶']}, 'evidence': [
                    {'field': 'required.categories', 'value': '红茶', 'source': 'CURRENT', 'quote': '红茶'}]})
            model = PlanningModel(payload)
            with patch('support_ai.task_repository._source_history', side_effect=AssertionError('Old sources loaded')):
                plan, _, _ = plan_turn(model, message, [], None, task_context=ctx)
            self.assertEqual(plan.task_action, 'create' if message.startswith('另外') else 'none')

    def test_cancel_current_and_noncurrent_have_distinct_owned_bindings(self):
        ctx = self.context()
        plan, _, _ = plan_turn(PlanningModel(None), '取消当前任务', [], None, task_context=ctx)
        self.assertEqual(plan.task_action, 'cancel')
        self.assertEqual(ctx.binding.id, ctx.records['T2'].id)
        message = '取消红茶那套'
        model = PlanningModel({'action': 'cancel', 'task_action': 'cancel', 'target_task_ref': 'T1',
            'standalone_question': message, 'requests': [{'kind': 'clarification', 'quote': message}]})
        plan, _, _ = plan_turn(model, message, [], None, task_context=ctx)
        self.assertEqual(ctx.binding.id, ctx.records['T1'].id)
        self.assertEqual(ctx.current_ref, 'T2')
        self.assertIn('已取消', plan.clarification_question)

    def test_unknown_cancelled_and_expired_targets_fail_without_fallback(self):
        for invalid in ('unknown', 'cancelled', 'expired'):
            ctx = self.context()
            ref = 'T5' if invalid == 'unknown' else 'T1'
            if invalid == 'cancelled':
                ctx.records['T1'].state.status = 'cancelled'
            if invalid == 'expired':
                ctx.records['T1'].expires_at = timezone.now() - timedelta(seconds=1)
            message = '回到红茶那套，重新推荐'
            with self.subTest(invalid=invalid), self.assertRaises(TaskBindingError):
                plan_turn(PlanningModel(self.proposal(message, ref=ref)), message, [], None, task_context=ctx)

    def test_illegal_operation_and_target_combinations_are_validation_errors(self):
        message = '回到红茶那套，重新推荐'
        for operation, ref in [('none', None), ('create', 'T1'), ('use', 'invented-uuid')]:
            with self.subTest(operation=operation, ref=ref), self.assertRaises(TaskBindingError):
                plan_turn(PlanningModel(self.proposal(message, task_action=operation, ref=ref)), message, [], None,
                          task_context=self.context())

    def test_two_recommendation_operations_are_not_silently_merged(self):
        ctx = self.context()
        message = '红茶改成400元，白茶改成600元'
        payload = self.proposal(message)
        payload['requests'] = [{'kind': 'recommendation', 'quote': '红茶改成400元'},
                               {'kind': 'recommendation', 'quote': '白茶改成600元'}]
        plan, _, previous = plan_turn(PlanningModel(payload), message, [], None, task_context=ctx)
        self.assertEqual(plan.task_action, 'clarify')
        self.assertTrue(plan.needs_clarification)
        self.assertIn('先选择', plan.clarification_question)
        self.assertIsNone(plan.purchase)
        self.assertFalse(plan.clear_fields)
        self.assertIsNone(ctx.binding)
        self.assertEqual(response_state(plan, {}, previous), ctx.active_state.model_dump())
        self.assertEqual(ctx.records['T1'].state.purchase.required.price_max, '300.00')
        self.assertEqual(ctx.records['T2'].state.purchase.required.price_max, '800.00')

    def test_exact_current_budget_scope_answer_keeps_fast_path(self):
        ctx = self.context()
        record = ctx.records['T2']
        record.state.purchase.required.price_basis = 'unknown'
        record.state.purchase.evidence = [item for item in record.state.purchase.evidence
                                          if item.field != 'required.price_basis']
        record.state.purchase.action = 'CLARIFY'
        record.state.purchase.missing_fields = ['budget_scope']
        record.state.status = 'pending'
        record.state.missing_fields = ['budget_scope']
        record._history[-1]['dialogue_state'] = record.state.model_dump()
        model = PlanningModel(None)
        plan, source, _ = plan_turn(model, '总价', [], None, task_context=ctx)
        self.assertEqual(source, 'rules')
        self.assertEqual(plan.task_action, 'use')
        self.assertEqual(ctx.binding.id, record.id)
        self.assertEqual(plan.purchase.required.price_basis, 'total')
        self.assertFalse(model.calls)
