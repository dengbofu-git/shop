"""Broad shopping requests and delegated choices must preserve real constraints."""
from unittest import TestCase
from unittest.mock import Mock

from .contracts import RecommendationIntent, validate_recommendation_branch
from .planning import build_plan
from .recommendation_delegation import delegated_choice
from .semantic_planning import DialogueState, plan_turn, response_state


class BroadRecommendationTests(TestCase):
    def setUp(self):
        self.model = Mock()
        self.model.with_structured_output.side_effect = AssertionError('Unexpected model path')

    def history(self, purchase=None, *, text='推荐商品', status='pending', limit=2, task='recommendation'):
        purchase = purchase or RecommendationIntent(action='CLARIFY', missing_fields=['category'])
        state = DialogueState(status=status, task=task, request=text, purchase=purchase,
                              limit=limit, missing_fields=purchase.missing_fields)
        return [{'turn_id': 't1', 'user_text': text, 'assistant_text': '请问想推荐哪类商品？',
                 'dialogue_state': state.model_dump()}]

    def test_generic_catalog_requests_do_not_require_a_category_or_model(self):
        for message in ('推荐商品', '推荐茶品', '帮我推荐两款商品', '请推荐一款茶叶'):
            with self.subTest(message=message):
                semantic, source, _ = plan_turn(self.model, message, [], None)
                self.assertEqual(source, 'rules')
                self.assertEqual([r.kind for r in semantic.requests], ['recommendation'])
                self.assertEqual(semantic.purchase.action, 'SEARCH')
                self.assertFalse(semantic.purchase.required.categories)
                self.assertFalse(semantic.needs_clarification)
        self.model.with_structured_output.assert_not_called()

    def test_delegated_recommendation_recovers_the_screenshot_idle_snapshot(self):
        history = [{'turn_id': 't1', 'user_text': '推荐商品',
                    'assistant_text': '请问想推荐哪类商品？例如绿茶、白茶或其他品类。',
                    'dialogue_state': DialogueState().model_dump()}]
        semantic, _, _ = plan_turn(self.model, '你直接推荐', history, None)
        self.assertEqual(semantic.action, 'new_request')
        self.assertEqual(semantic.purchase.action, 'SEARCH')
        self.assertFalse(semantic.purchase.required.categories)
        self.assertFalse(semantic.source_turn_ids)

    def test_pending_optional_category_accepts_delegation_and_keeps_result_count(self):
        for message in ('你直接推荐', '你帮我选吧', '都可以', '哪类都行', '随便推荐'):
            with self.subTest(message=message):
                semantic, source, previous = plan_turn(self.model, message, self.history(), None)
                self.assertEqual(source, 'rules')
                self.assertEqual(semantic.action, 'supplement')
                self.assertEqual(semantic.purchase.action, 'SEARCH')
                self.assertFalse(semantic.purchase.missing_fields)
                saved = response_state(semantic, {}, previous)
                self.assertEqual(saved['limit'], 2)
                self.assertEqual(saved['status'], 'completed')

    def test_known_price_and_exclusions_survive_delegation(self):
        text = '推荐商品，单价不超过100元，不要红茶'
        purchase = RecommendationIntent(action='CLARIFY', required={'price_max': '100', 'price_basis': 'unit'},
            excluded={'categories': ['红茶']}, missing_fields=['category'], evidence=[
                {'field': 'required.price_max', 'value': '100', 'quote': '100', 'source': 'CONTEXT', 'source_id': 't1'},
                {'field': 'required.price_basis', 'value': 'unit', 'quote': '单价', 'source': 'CONTEXT', 'source_id': 't1'},
                {'field': 'excluded.categories', 'value': '红茶', 'quote': '红茶', 'source': 'CONTEXT', 'source_id': 't1'}])
        semantic, _, _ = plan_turn(self.model, '你直接推荐', self.history(purchase, text=text), None)
        self.assertEqual(semantic.purchase.required.price_max, '100.00')
        self.assertEqual(semantic.purchase.required.price_basis, 'unit')
        self.assertEqual(semantic.purchase.excluded.categories, ['红茶'])
        self.assertEqual(semantic.purchase.action, 'SEARCH')

    def test_delegation_does_not_guess_missing_budget_scope(self):
        purchase = RecommendationIntent(action='CLARIFY', required={'price_max': '400', 'price_basis': 'unknown'},
            missing_fields=['category', 'budget_scope'], evidence=[
                {'field': 'required.price_max', 'value': '400', 'quote': '400', 'source': 'CONTEXT', 'source_id': 't1'}])
        semantic, _, _ = plan_turn(self.model, '你直接推荐', self.history(purchase, text='推荐400元的茶'), None)
        self.assertEqual(semantic.purchase.required.price_max, '400.00')
        validated = validate_recommendation_branch(semantic.purchase, tool='recommend_products')
        self.assertEqual(validated.action, 'CLARIFY')
        self.assertEqual(validated.missing_fields, ['budget_scope'])

    def test_invalid_existing_category_is_not_dropped(self):
        purchase = RecommendationIntent(action='CLARIFY', required={'categories': ['未知茶类']},
            missing_fields=['category'], evidence=[{'field': 'required.categories', 'value': '未知茶类',
                'quote': '未知茶类', 'source': 'CONTEXT', 'source_id': 't1'}])
        semantic, _, _ = plan_turn(self.model, '你直接推荐', self.history(purchase, text='推荐未知茶类'), None)
        self.assertEqual(semantic.purchase.required.categories, ['未知茶类'])
        self.assertIn('category', semantic.purchase.missing_fields)

    def test_expired_prior_evidence_cannot_be_broadened_away(self):
        purchase = RecommendationIntent(action='CLARIFY', required={'price_max': '100', 'price_basis': 'unit'},
            missing_fields=['category'], evidence=[
                {'field': 'required.price_max', 'value': '100', 'quote': '100', 'source': 'CONTEXT', 'source_id': 'expired'},
                {'field': 'required.price_basis', 'value': 'unit', 'quote': '单价', 'source': 'CONTEXT', 'source_id': 't1'}])
        with self.assertRaises(ValueError):
            plan_turn(self.model, '你直接推荐', self.history(purchase, text='推荐单价100的茶'), None)

    def test_implicit_delegation_needs_an_active_pending_purchase(self):
        for history in ([], self.history(status='completed'), self.history(task='after_sales')):
            for message in ('都可以', '你帮我选吧', '直接选', '随便挑'):
                with self.subTest(history=history, message=message), self.assertRaisesRegex(AssertionError, 'Unexpected model'):
                    plan_turn(self.model, message, history, None)

    def test_completed_purchase_does_not_leak_conditions_to_new_delegated_request(self):
        purchase = RecommendationIntent(action='SEARCH', required={'categories': ['绿茶']}, evidence=[
            {'field': 'required.categories', 'value': '绿茶', 'quote': '绿茶', 'source': 'CONTEXT', 'source_id': 't1'}])
        semantic, _, _ = plan_turn(self.model, '你直接推荐', self.history(purchase, text='推荐绿茶', status='completed'), None)
        self.assertEqual(semantic.action, 'new_request')
        self.assertFalse(semantic.purchase.required.categories)

    def test_shortcut_does_not_swallow_extra_conditions_or_negation(self):
        for message in ('你直接推荐，不要红茶', '你直接推荐100元的茶', '不要直接推荐',
                        '你直接推荐有机茶', '你帮我选两款白茶'):
            with self.subTest(message=message), self.assertRaisesRegex(AssertionError, 'Unexpected model'):
                self.assertFalse(delegated_choice(message, pending_purchase=True))
                plan_turn(self.model, message, self.history(), None)
        self.assertFalse(delegated_choice('你直接推荐并查一下订单', pending_purchase=True))

    def test_optional_category_never_changes_bundle_routing(self):
        purchase = RecommendationIntent(action='CLARIFY', required={'budget_max': '200', 'price_basis': 'total'},
            missing_fields=['category'], evidence=[
                {'field': 'required.budget_max', 'value': '200', 'quote': '200', 'source': 'CONTEXT', 'source_id': 't1'},
                {'field': 'required.price_basis', 'value': 'total', 'quote': '总价', 'source': 'CONTEXT', 'source_id': 't1'}])
        semantic, source, _ = plan_turn(self.model, '你直接推荐', self.history(purchase, text='推荐总价200的商品'), None)
        plan = build_plan(semantic.requests, source, '你直接推荐', purchase=semantic.purchase)
        self.assertEqual(plan.steps[0].tool, 'recommend_bundle')
        self.assertEqual(semantic.purchase.required.budget_max, '200.00')
