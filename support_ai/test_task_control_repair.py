"""One bounded semantic correction for task-control enum conflicts only."""
import copy
from datetime import timedelta
from unittest import TestCase

from django.utils import timezone
from langchain_core.runnables import Runnable, RunnableLambda

from . import test_task_binding as fixtures
from .cost_control import CostPolicy, ModelBudgetExceeded, RequestBudget, bind_budget, current_budget
from .semantic_planning import SemanticPlan, plan_turn
from .task_binding import TaskBindingError, TaskControlConflict


class QueuePlanningModel(Runnable):
    def __init__(self, values):
        self.values = copy.deepcopy(values)
        self.calls = []
        self.schemas = []

    def with_structured_output(self, schema):
        if not issubclass(schema, SemanticPlan) or schema.__name__ != 'SemanticPlan':
            raise AssertionError('Task-control correction must use the original semantic schema')
        self.schemas.append(schema)

        def invoke(prompt):
            budget = current_budget()
            reservation = budget.reserve('planning', 1, 1) if budget is not None else None
            try:
                self.calls.append(prompt.to_messages())
                if not self.values:
                    raise AssertionError('Unbounded task-control correction')
                value = self.values.pop(0)
                return value(prompt) if callable(value) else value
            finally:
                if reservation is not None:
                    budget.settle(reservation, {'input_tokens': 1, 'output_tokens': 1})
        return RunnableLambda(invoke)

    def invoke(self, input, config=None, **kwargs):
        raise AssertionError('No free-form model calls')


class TaskControlRepairTests(TestCase):
    message = '再按原条件推荐一次。'

    def context(self):
        return fixtures.TaskBindingTests().context()

    def proposal(self, *, action='follow_up', operation='use', ref='T1'):
        return {'action': action, 'task_action': operation, 'target_task_ref': ref,
            'standalone_question': self.message,
            'requests': [{'kind': 'recommendation', 'quote': self.message}],
            'purchase': {'action': 'SEARCH'}}

    def test_new_request_use_is_replanned_once_with_empty_delta_and_same_input_directory(self):
        context = self.context()
        before = {ref: record.state.model_dump() for ref, record in context.records.items()}
        model = QueuePlanningModel([self.proposal(action='new_request'), self.proposal()])
        plan, source, previous = plan_turn(model, self.message, context.records['T2'].history,
                                         None, task_context=context)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(source, 'model')
        self.assertEqual(plan.action, 'modify')
        self.assertEqual(plan.task_action, 'use')
        self.assertEqual(context.binding.id, context.records['T1'].id)
        self.assertEqual(plan.purchase.required.categories, ['红茶'])
        self.assertEqual(plan.purchase.required.price_max, '300.00')
        self.assertEqual(previous.task_id, str(context.records['T1'].id))
        self.assertEqual(before, {ref: record.state.model_dump() for ref, record in context.records.items()})
        first, second = (calls[-1].content for calls in model.calls)
        self.assertEqual(first, second.split('\n服务端控制契约补正：')[0])
        self.assertIn('use_requires_continuation_action', second)
        self.assertNotIn('服务端控制契约补正', first)
        self.assertIn('purchase仅给空增量', model.calls[1][0].content)

    def test_successful_plan_has_no_extra_model_call(self):
        context = self.context()
        model = QueuePlanningModel([self.proposal()])
        plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 1)

    def test_repeated_control_conflict_propagates_and_leaves_no_binding(self):
        context = self.context()
        model = QueuePlanningModel([self.proposal(action='new_request')] * 3)
        with self.assertRaises(TaskBindingError) as caught:
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertNotIsInstance(caught.exception, TaskControlConflict)
        self.assertEqual(len(model.calls), 2)
        self.assertIsNone(context.binding)

    def test_mixed_navigation_recursion_shares_one_correction_allowance(self):
        context = self.context()

        def proposal(prompt, action='new_request'):
            current = prompt.to_messages()[-1].content.split('本轮原话：', 1)[1].split('\n安全历史：', 1)[0]
            value = self.proposal(action=action)
            value['standalone_question'] = current
            value['requests'][0]['quote'] = current
            return value

        model = QueuePlanningModel([proposal] * 5)
        message = '查看全部商品，并再按原条件推荐一次。'
        with self.assertRaises(TaskBindingError):
            plan_turn(model, message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 2)
        self.assertIsNone(context.binding)

        # A later request gets a fresh allowance after the failed call unwinds.
        model = QueuePlanningModel([proposal, lambda prompt: proposal(prompt, action='follow_up')])
        plan, _, _ = plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(plan.action, 'modify')
        self.assertEqual(len(model.calls), 2)

    def test_control_correction_schema_pins_the_verified_operation_and_target(self):
        context = self.context()
        model = QueuePlanningModel([self.proposal(action='new_request'), self.proposal()])
        plan_turn(model, self.message, [], None, task_context=context)
        properties = model.schemas[1].model_json_schema()['properties']
        self.assertEqual(properties['action']['enum'], ['supplement', 'modify', 'follow_up', 'clarify'])
        self.assertEqual(properties['task_action']['const'], 'use')
        self.assertEqual(properties['target_task_ref']['const'], 'T1')
        for invalid in (self.proposal(action='new_request'), self.proposal(ref='T2'),
                        self.proposal(operation='cancel')):
            with self.assertRaises(ValueError):
                model.schemas[1].model_validate(invalid)

    def test_invalid_target_does_not_receive_a_control_repair(self):
        for invalid in ('unknown', 'cancelled', 'expired'):
            context = self.context()
            ref = 'T5' if invalid == 'unknown' else 'T1'
            if invalid == 'cancelled':
                context.records['T1'].state.status = 'cancelled'
            elif invalid == 'expired':
                context.records['T1'].expires_at = timezone.now() - timedelta(seconds=1)
            model = QueuePlanningModel([self.proposal(action='new_request', ref=ref), self.proposal()])
            with self.subTest(invalid=invalid), self.assertRaises(TaskBindingError) as caught:
                plan_turn(model, self.message, [], None, task_context=context)
            self.assertNotIsInstance(caught.exception, TaskControlConflict)
            self.assertEqual(len(model.calls), 1)
            self.assertIsNone(context.binding)

    def test_bad_current_quote_is_not_a_control_conflict(self):
        context = self.context()
        payload = self.proposal(action='new_request')
        payload['requests'][0]['quote'] = '另一段并不存在的原话'
        model = QueuePlanningModel([payload, self.proposal()])
        with self.assertRaises(TaskBindingError):
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 1)
        self.assertIsNone(context.binding)

    def test_evidence_failure_is_not_retried_as_a_control_error(self):
        context = self.context()
        payload = self.proposal()
        payload['purchase'] = {'action': 'SEARCH', 'required': {'price_max': '400'}, 'evidence': [
            {'field': 'required.price_max', 'value': '400', 'source': 'CONTEXT',
             'source_id': 'unknown-turn', 'quote': '400元'}]}
        model = QueuePlanningModel([payload, self.proposal()])
        with self.assertRaises(TaskBindingError):
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 1)
        self.assertIsNone(context.binding)

    def test_correction_does_not_weaken_target_or_source_validation(self):
        for failure in ('target', 'other_owned_target', 'operation', 'source'):
            context = self.context()
            repaired = self.proposal(ref={'target': 'T5', 'other_owned_target': 'T2'}.get(failure, 'T1'))
            if failure == 'operation':
                repaired = self.proposal(action='new_request', operation='create', ref=None)
            if failure == 'source':
                repaired['purchase'] = {'action': 'SEARCH', 'required': {'price_max': '400'}, 'evidence': [
                    {'field': 'required.price_max', 'value': '400', 'source': 'CONTEXT',
                     'source_id': 'recent-white', 'quote': '400元'}]}
            model = QueuePlanningModel([self.proposal(action='new_request'), repaired, self.proposal()])
            with self.subTest(failure=failure), self.assertRaises(TaskBindingError):
                plan_turn(model, self.message, context.records['T2'].history, None, task_context=context)
            self.assertEqual(len(model.calls), 2)
            self.assertIsNone(context.binding)

    def test_create_control_correction_cannot_reuse_an_existing_task(self):
        context = self.context()
        model = QueuePlanningModel([
            self.proposal(action='modify', operation='create', ref=None), self.proposal()])
        with self.assertRaises(TaskBindingError):
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 2)
        self.assertIsNone(context.binding)

    def test_repair_uses_existing_request_budget_and_cannot_exceed_it(self):
        context = self.context()
        model = QueuePlanningModel([self.proposal(action='new_request'), self.proposal()])
        budget = RequestBudget(CostPolicy(max_calls=8, max_input_tokens=100, max_output_tokens=100))
        for _ in range(7):
            budget.settle(budget.reserve('planning', 1, 1), {'input_tokens': 1, 'output_tokens': 1})
        with bind_budget(budget), self.assertRaises(ModelBudgetExceeded):
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(budget.calls, 8)
        self.assertEqual(budget.rejected_calls, 1)
        self.assertIsNone(context.binding)

    def test_create_with_modify_action_is_replanned_without_inheriting_current_budget(self):
        context = self.context()
        invalid = self.proposal(action='modify', operation='create', ref=None)
        valid = self.proposal(action='new_request', operation='create', ref=None)
        model = QueuePlanningModel([invalid, valid])
        plan, _, _ = plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 2)
        self.assertEqual(context.binding.operation, 'create')
        self.assertIsNone(plan.purchase.required.price_max)
        self.assertEqual(plan.purchase.required.categories, [])

    def test_cancel_with_wrong_action_replans_but_expired_target_never_retries(self):
        invalid = self.proposal(action='follow_up', operation='cancel')
        invalid['purchase'] = None
        invalid['requests'][0]['kind'] = 'clarification'
        valid = copy.deepcopy(invalid)
        valid['action'] = 'cancel'
        context = self.context()
        model = QueuePlanningModel([invalid, valid])
        plan, _, _ = plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(plan.action, 'cancel')
        self.assertEqual(context.binding.operation, 'cancel')
        self.assertEqual(len(model.calls), 2)
        context = self.context()
        context.records['T1'].expires_at = timezone.now() - timedelta(seconds=1)
        model = QueuePlanningModel([invalid, valid])
        with self.assertRaises(TaskBindingError):
            plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(len(model.calls), 1)

    def test_legacy_planner_does_not_add_control_corrections(self):
        # No TaskContext is the feature-off path: task enums never alter its
        # original planning and purchase-evidence validation behavior.
        payload = self.proposal(action='new_request')
        model = QueuePlanningModel([payload, self.proposal()])
        plan, _, _ = plan_turn(model, self.message, [], None)
        self.assertEqual(plan.action, 'new_request')
        self.assertEqual(len(model.calls), 1)
