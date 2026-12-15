"""Rerun a verified recommendation without inventing new purchase facts."""
from unittest import TestCase
from datetime import timedelta

from django.utils import timezone

from . import test_task_binding as fixtures
from .contracts import RecommendationOptions
from .semantic_planning import plan_turn, response_state
from .task_binding import TaskBindingError
from .task_repository import _changed_fields


class TaskRerunTests(TestCase):
    message = '那就还是红茶那套，按原来的要求再给一次。'

    def context(self):
        context = fixtures.TaskBindingTests().context()
        context.records['T1'].state.recommendation = RecommendationOptions()
        return context

    def payload(self, **updates):
        return dict(action='follow_up', task_action='use', target_task_ref='T1',
                    standalone_question=self.message, requests=[dict(kind='recommendation', quote=self.message)],
                    purchase=None, **updates)

    def test_null_purchase_rerun_revalidates_the_selected_state_without_changing_it(self):
        context = self.context()
        before = context.records['T1'].state.model_dump()
        plan, _, previous = plan_turn(fixtures.PlanningModel(self.payload()), self.message,
                                      context.records['T2'].history, None, task_context=context)
        self.assertEqual(plan.action, 'modify')
        self.assertEqual(context.binding.id, context.records['T1'].id)
        self.assertEqual(plan.purchase.model_dump(), previous.purchase.model_dump())
        snapshot = response_state(plan, {'product_intent': plan.purchase.model_dump(),
            'tasks': [{'tool': 'recommend_products', 'status': 'success'}]}, previous)
        self.assertEqual(_changed_fields(before, snapshot), [])
        self.assertEqual(snapshot, before)
        self.assertEqual(context.records['T1'].state.model_dump(), before)

    def test_null_purchase_cannot_hide_a_delta_or_mixed_request(self):
        for invalid in ('modify', 'supplement', 'clear', 'reference', 'limit', 'mixed'):
            context = self.context()
            payload = self.payload()
            if invalid in ('modify', 'supplement'):
                payload['action'] = invalid
            elif invalid == 'clear':
                payload['clear_fields'] = ['required.price_max']
            elif invalid == 'reference':
                payload['result_reference'] = {'turn_id': 'old-red', 'position': 1}
            elif invalid == 'limit':
                payload['requests'][0]['limit'] = 3
            else:
                payload['requests'].append(dict(kind='navigation', quote=self.message, navigation_target='buyer_products'))
            with self.subTest(invalid=invalid), self.assertRaises(TaskBindingError):
                plan_turn(fixtures.PlanningModel(payload), self.message, [], None, task_context=context)
            self.assertIsNone(context.binding)

    def test_bad_or_expired_task_is_not_rerun(self):
        for invalid in ('unknown', 'cancelled', 'expired'):
            context = self.context()
            payload = self.payload()
            if invalid == 'unknown':
                payload['target_task_ref'] = 'T5'
            elif invalid == 'cancelled':
                context.records['T1'].state.status = 'cancelled'
            else:
                context.records['T1'].expires_at = timezone.now() - timedelta(seconds=1)
            with self.subTest(invalid=invalid), self.assertRaises(TaskBindingError):
                plan_turn(fixtures.PlanningModel(payload), self.message, [], None, task_context=context)
            self.assertIsNone(context.binding)

    def test_unavailable_or_foreign_saved_conditions_are_not_rerun(self):
        for field in ('source_id', 'quote'):
            context = self.context()
            evidence = context.records['T1'].state.purchase.evidence[0]
            setattr(evidence, field, 'not-a-saved-source')
            with self.subTest(field=field), self.assertRaises(TaskBindingError):
                plan_turn(fixtures.PlanningModel(self.payload()), self.message, [], None, task_context=context)
            self.assertIsNone(context.binding)
