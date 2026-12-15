"""Model prompts keep results while application-only task bindings stay local."""
from copy import deepcopy
from unittest import TestCase

from .model_context import model_context


class ModelContextTests(TestCase):
    def test_removes_private_binding_and_scope_metadata_at_every_depth(self):
        value = [{'turn_id': 'turn-1', 'user_text': '解释第二款',
            'recommendation_task_id': '11111111-1111-4111-8111-111111111111',
            'dialogue_state': {'task_id': 'private-task', 'task_revision': 7,
                'purchase': {'required': {'categories': ['乌龙茶']},
                    'evidence': [{'quote': '总的', 'context_turn_id': 'turn-0'}]}},
            'budget_scope_evidence': [{'field': 'required.price_basis'}],
            'product_references': [{'position': 2, 'product_name': '合成乌龙茶乙'}]}]
        before = deepcopy(value)
        result = model_context(value)
        self.assertNotIn('recommendation_task_id', result[0])
        self.assertNotIn('task_id', result[0]['dialogue_state'])
        self.assertNotIn('task_revision', result[0]['dialogue_state'])
        self.assertNotIn('context_turn_id', result[0]['dialogue_state']['purchase']['evidence'][0])
        self.assertNotIn('budget_scope_evidence', result[0])
        self.assertEqual(result[0]['product_references'], value[0]['product_references'])
        self.assertEqual(value, before)

    def test_same_projection_is_shared_with_semantic_planning(self):
        from .semantic_planning import _model_context
        value = {'recommendation_task_id': 'private', 'user_text': '继续', 'turn_id': 'turn-1'}
        self.assertEqual(model_context(value), _model_context(value))
