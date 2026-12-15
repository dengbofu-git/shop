"""Task-bound product reads keep purchase state and verify saved result identities."""
from copy import deepcopy
from unittest import TestCase

from .semantic_planning import plan_turn, response_state
from .task_binding import TaskBindingError
from . import test_task_binding as fixtures


class TaskResultFollowupTests(TestCase):
    message = '这套里第二款为什么适合我？'

    def context_and_history(self):
        context = fixtures.TaskBindingTests().context()
        red = context.records['T1']
        context.current_ref = 'T1'
        context.active_state = red.state
        context.active_task_id = red.id
        source = {'turn_id': 'result-red', 'user_text': '按原条件再推荐一次',
                  'assistant_text': '这套有两款红茶。', 'intent': 'recommendation',
                  'recommendation_task_id': str(red.id), 'product_references': [
                      {'sku_id': 71, 'name': '100g', 'product_name': '合成红茶一'},
                      {'sku_id': 77, 'name': '200g', 'product_name': '合成红茶二'}]}
        history = [source]
        context.recent_history = deepcopy(history)
        return context, history

    def proposal(self, *, kind='recommendation_explanation', turn_id='result-red', position=2):
        return {'action': 'follow_up', 'task_action': 'use', 'target_task_ref': 'T1',
                'standalone_question': self.message,
                'requests': [{'kind': kind, 'quote': self.message}],
                'source_turn_ids': [turn_id],
                'result_reference': {'turn_id': turn_id, 'position': position}}

    def test_task_result_explanation_reaches_reference_validation_without_becoming_a_switch(self):
        context, history = self.context_and_history()
        original = context.active_state.model_dump()
        model = fixtures.PlanningModel(self.proposal())
        plan, source, previous = plan_turn(model, self.message, history, None, task_context=context)
        self.assertEqual(source, 'model')
        self.assertEqual(plan.requests[0].kind, 'recommendation_explanation')
        self.assertEqual(plan.result_reference.turn_id, 'result-red')
        self.assertEqual(plan.result_reference.position, 2)
        self.assertIsNone(plan.purchase)
        self.assertEqual(previous.model_dump(), original)
        self.assertEqual(response_state(plan, {}, previous), original)
        self.assertEqual(len(model.calls), 1)

    def test_task_product_details_preserve_the_same_purchase_snapshot(self):
        context, history = self.context_and_history()
        original = context.active_state.model_dump()
        model = fixtures.PlanningModel(self.proposal(kind='product_details'))
        plan, _, previous = plan_turn(model, self.message, history, None, task_context=context)
        self.assertEqual(plan.requests[0].kind, 'product_details')
        self.assertEqual(response_state(plan, {}, previous), original)
        self.assertEqual(context.records['T1'].revision, 3)

    def test_unknown_and_out_of_range_saved_products_are_still_rejected(self):
        for turn_id, position in [('outside-conversation', 1), ('result-red', 3)]:
            context, history = self.context_and_history()
            model = fixtures.PlanningModel(self.proposal(turn_id=turn_id, position=position))
            with self.subTest(turn_id=turn_id, position=position), self.assertRaises(TaskBindingError):
                plan_turn(model, self.message, history, None, task_context=context)
            self.assertIsNone(context.binding)
            self.assertEqual(len(model.calls), 1)

    def test_result_reference_requires_its_declared_source(self):
        context, history = self.context_and_history()
        payload = self.proposal()
        payload['source_turn_ids'] = []
        with self.assertRaises(TaskBindingError):
            plan_turn(fixtures.PlanningModel(payload), self.message, history, None, task_context=context)

    def test_a_selected_task_cannot_borrow_another_tasks_result(self):
        context, history = self.context_and_history()
        history[0]['recommendation_task_id'] = str(context.records['T2'].id)
        with self.assertRaises(TaskBindingError):
            plan_turn(fixtures.PlanningModel(self.proposal()), self.message, history, None, task_context=context)
        self.assertIsNone(context.binding)

    def test_a_result_read_does_not_allow_condition_clearing_or_new_purchase_slots(self):
        for update in ({'clear_fields': ['required.brands']},
                       {'purchase': {'action': 'SEARCH'}}):
            context, history = self.context_and_history()
            payload = dict(self.proposal(), **update)
            with self.subTest(update=update), self.assertRaises(TaskBindingError):
                plan_turn(fixtures.PlanningModel(payload), self.message, history, None, task_context=context)
            self.assertIsNone(context.binding)

    def test_a_missing_task_cannot_be_recovered_by_a_valid_product_reference(self):
        context, history = self.context_and_history()
        payload = self.proposal()
        payload['target_task_ref'] = 'T5'
        model = fixtures.PlanningModel(payload)
        with self.assertRaises(TaskBindingError):
            plan_turn(model, self.message, history, None, task_context=context)
        self.assertEqual(len(model.calls), 1)

    def test_v2_result_without_internal_task_identity_is_not_a_wildcard(self):
        context, history = self.context_and_history()
        history[0].pop('recommendation_task_id')
        with self.assertRaises(TaskBindingError):
            plan_turn(fixtures.PlanningModel(self.proposal()), self.message, history, None, task_context=context)

    def test_purchase_only_source_does_not_become_a_product_result(self):
        context, history = self.context_and_history()
        payload = self.proposal(turn_id='old-red', position=1)
        with self.assertRaisesRegex(TaskBindingError, 'saved conversation results'):
            plan_turn(fixtures.PlanningModel(payload), self.message, history, None, task_context=context)

    def test_only_the_exact_verified_legacy_result_is_compatible_without_v2_metadata(self):
        from .semantic_planning import DialogueState
        for source_id, allowed in [('turn-12', True), ('other-result', False)]:
            context, history = self.context_and_history()
            record = context.records['T1']
            record.is_legacy = True
            record.last_changed_turn_id = 12
            record.state = DialogueState(status='completed', task='recommendation',
                request=record.state.request, purchase=record.state.purchase)
            context.active_state = record.state
            history[0].pop('recommendation_task_id')
            history[0]['turn_id'] = source_id
            model = fixtures.PlanningModel(self.proposal(turn_id=source_id))
            if allowed:
                plan, _, _ = plan_turn(model, self.message, history, None, task_context=context)
                self.assertEqual(plan.result_reference.position, 2)
            else:
                with self.assertRaises(TaskBindingError):
                    plan_turn(model, self.message, history, None, task_context=context)

    def test_internal_result_task_identity_never_enters_the_model_prompt(self):
        context, history = self.context_and_history()
        model = fixtures.PlanningModel(self.proposal())
        plan_turn(model, self.message, history, None, task_context=context)
        prompt = '\n'.join(message.content for message in model.calls[0])
        self.assertNotIn('recommendation_task_id', prompt)
        self.assertNotIn(str(context.records['T1'].id), prompt)
