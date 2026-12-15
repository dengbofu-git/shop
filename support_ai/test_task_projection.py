"""Public task snapshots hide condition provenance on every response surface."""
from copy import deepcopy
import json

from django.test import SimpleTestCase, override_settings

from .conversation_history import history_value
from .streaming import frame
from .task_projection import public_response, support_contract


class TaskProjectionTests(SimpleTestCase):
    def snapshot(self, version='2.0'):
        intent = {'action': 'SEARCH', 'required': {'categories': ['红茶'], 'budget_max': '300.00'},
                  'evidence': [{'field': 'required.categories', 'source': 'CONTEXT',
                                'source_id': 'private-condition-source', 'quote': '红茶'}]}
        return {
            'answer': '推荐的红茶搭配。',
            'dialogue_state': {'version': version, 'purchase': deepcopy(intent)},
            'product_intent': deepcopy(intent),
            'task_plan': {'steps': [{'id': 's1', 'tool': 'recommend_bundle',
                                    'purchase_intent': deepcopy(intent)}]},
            'recommendations': [{'sku_id': 7, 'product_name': '合成红茶', 'price': '20.00',
                                 'currency': 'CNY', 'quantity': 2, 'line_subtotal': '40.00'}],
            'recommendation_bundles': [{'bundle_id': 'bundle-abcd', 'items': [{'sku_id': 7}],
                                       'subtotal': '40.00'}],
            'grounding': {'knowledge': [{'evidence': ['public-knowledge-evidence'],
                                         'sources': [{'title': '公开茶类资料'}]}]},
        }

    def assert_task_projection(self, result):
        self.assertNotIn('dialogue_state', result)
        self.assertNotIn('evidence', result['product_intent'])
        self.assertNotIn('evidence', result['task_plan']['steps'][0]['purchase_intent'])
        self.assertNotIn('private-condition-source', json.dumps(result))
        self.assertEqual(result['product_intent']['required']['categories'], ['红茶'])
        self.assertEqual(result['task_plan']['steps'][0]['purchase_intent']['required']['budget_max'], '300.00')

    def test_v2_json_removes_nested_sources_and_preserves_public_facts(self):
        original = self.snapshot()
        before = deepcopy(original)
        result = public_response(original)
        self.assert_task_projection(result)
        self.assertEqual(result['recommendations'], before['recommendations'])
        self.assertEqual(result['recommendation_bundles'], before['recommendation_bundles'])
        self.assertEqual(result['grounding'], before['grounding'])
        self.assertEqual(original, before)

    def test_historical_pages_apply_task_scope_per_turn(self):
        result = history_value({'turns': [
            {'response': self.snapshot('1.0')}, {'response': self.snapshot()}]})
        self.assert_task_projection(result['turns'][1]['response'])
        legacy = result['turns'][0]['response']
        self.assertEqual(legacy['dialogue_state']['version'], '1.0')
        self.assertIn('evidence', legacy['product_intent'])
        self.assertIn('evidence', legacy['task_plan']['steps'][0]['purchase_intent'])

    def test_sse_done_projects_raw_and_already_projected_snapshots(self):
        raw = self.snapshot()
        for value in (raw, public_response(raw)):
            with self.subTest(projected='dialogue_state' not in value):
                encoded = frame('done', value).decode('utf-8')
                self.assertTrue(encoded.startswith('event: done\n'))
                result = json.loads(encoded.split('\ndata: ', 1)[1])
                self.assert_task_projection(result)

    @override_settings(SUPPORT_TASK_STATE_ENABLED=False)
    def test_disabled_feature_keeps_legacy_response_contract(self):
        original = self.snapshot('1.0')
        self.assertEqual(support_contract(), 'focused-query-v1')
        self.assertEqual(public_response(original), original)

    @override_settings(SUPPORT_TASK_STATE_ENABLED=False)
    def test_disabled_feature_still_hides_sources_in_saved_v2_history(self):
        self.assert_task_projection(history_value(self.snapshot()))

    def test_task_identity_and_source_hiding_survive_repeated_projection(self):
        raw = self.snapshot()
        identity = '00000000-0000-0000-0000-138001380000'
        raw.update(task_summary={'id': identity, 'title': '红茶推荐', 'revision': 2,
                                 'status': 'completed', 'expires_at': 'private-condition-source'},
                   task_directory=[], task_update={'task_id': identity})
        result = public_response(public_response(raw))
        self.assert_task_projection(result)
        self.assertEqual(result['task_summary']['id'], identity)
        self.assertEqual(set(result['task_summary']), {'id', 'title', 'revision', 'status'})
        self.assertNotIn('task_update', result)

    def test_strict_trace_metadata_survives_while_free_text_is_redacted(self):
        trace_id = 'a' * 21 + '13800138000'
        result = public_response({'trace_id': trace_id, 'answer': '原文：' + trace_id})
        self.assertEqual(result['trace_id'], trace_id)
        self.assertNotIn('13800138000', result['answer'])

    def test_invalid_trace_metadata_does_not_bypass_pii_redaction(self):
        for trace_id in ('13800138000', 'a' * 21 + '13800138000!', 'A' * 21 + '13800138000'):
            with self.subTest(trace_id=trace_id):
                result = public_response({'trace_id': trace_id})
                self.assertNotIn('13800138000', result['trace_id'])
