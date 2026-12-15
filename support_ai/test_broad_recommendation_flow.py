"""Offline graph/MCP/catalog regressions for broad and delegated purchases.

Run only against an isolated PostgreSQL test database.
The graph has no model, and the explicit MCP fixture uses the real contracts
and catalog backend without starting an external service.
"""
from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase

from goods.models import Catalog, SKU, SPU
from users.models import UserProfile

from .context import context_from_turns
from .contracts import RecommendationIntent, RecommendationOptions
from .mcp_testing import create_tool_handlers
from .semantic_planning import DialogueState
from .workflow import build_graph


class BroadRecommendationFlowTests(TestCase):
    def setUp(self):
        merchant = UserProfile.objects.create(
            username='broadshop', user_type='merchant', is_active=True)
        self.products = {}
        for category_name, price in (('绿茶', '45.00'), ('白茶', '30.00'), ('红茶', '35.00')):
            category = Catalog.objects.create(name=category_name)
            product = SPU.objects.create(name='合成' + category_name, catalog=category, merchant=merchant)
            self.products[category_name] = SKU.objects.create(
                spu=product, name='合成' + category_name + '100g', caption='离线测试商品',
                price=price, market_price=price, cost_price='10.00', stock=20, is_launched=True)

    def invoke(self, message, *, history=None, memory=None):
        def factory(state):
            return create_tool_handlers(
                None, None, state['safe_message'], state['resolved_question'],
                state.get('recent_turns', []), state.get('memory'))

        return build_graph(None, tool_factory=factory).invoke({
            'message': message, 'recent_turns': history or [], 'memory': memory})['response']

    def history(self, message, response, *, turn_id=1):
        # Use the production committed-context projection, including conversion
        # of CURRENT provenance and the bounded dialogue snapshot.
        return context_from_turns([SimpleNamespace(
            pk=turn_id, user_text=message, answer=response['answer'],
            intent=response['intent'], response=response)])

    def legacy_pending(self, *, memory=None, purchase=None, message='推荐商品', limit=4):
        if purchase is None:
            preferred = memory['preferences'] if memory else {}
            purchase = RecommendationIntent(
                action='CLARIFY', preferred=preferred, missing_fields=['category'],
                evidence=[{'field': 'preferred.categories', 'value': category,
                           'source': 'MEMORY', 'source_id': memory['id'], 'quote': category}
                          for category in preferred.get('categories', [])])
        state = DialogueState(
            status='pending', task='recommendation', request=message,
            purchase=purchase, limit=limit, missing_fields=purchase.missing_fields,
            recommendation=RecommendationOptions(mode='flat', include_reasons=True))
        response = {
            'answer': '请问想推荐哪类商品？例如绿茶、白茶或其他品类。',
            'intent': 'clarification', 'dialogue_state': state.model_dump(),
            'tasks': [{'id': 's1', 'tool': 'ask_clarification', 'status': 'needs_clarification'}],
        }
        return self.history(message, response)

    def assert_recommendations(self, response, categories):
        self.assertEqual(response['tasks'], [
            {'id': 's1', 'tool': 'recommend_products', 'status': 'success'}])
        self.assertEqual(response['intent_source'], 'rules')
        self.assertFalse(response['clarification_required'])
        self.assertFalse(response['compliance_blocked'])
        self.assertEqual(response['diagnostics'], [])
        self.assertEqual(response['recommendation_status'], 'MATCHED')
        cards = response['recommendations']
        self.assertEqual({card['category'] for card in cards}, set(categories))
        self.assertTrue(any(card['product_name'] in response['answer'] for card in cards))
        for card in cards:
            sku = self.products[card['category']]
            self.assertEqual(card['sku_id'], sku.pk)
            self.assertEqual(card['price'], format(Decimal(sku.price), '.2f'))
            self.assertEqual(card['currency'], 'CNY')
            self.assertIn(str(sku.pk), card['detail_url'])

    def test_two_turn_generic_purchase_then_delegation_reaches_live_cards(self):
        first = self.invoke('推荐商品')
        self.assert_recommendations(first, self.products)
        self.assertEqual(first['dialogue_state']['status'], 'completed')
        second = self.invoke('你直接推荐', history=self.history('推荐商品', first))
        self.assert_recommendations(second, self.products)
        self.assertEqual(second['product_intent']['required']['categories'], [])

    def test_saved_pending_category_recovers_without_using_assistant_examples_as_filters(self):
        history = self.legacy_pending()
        response = self.invoke('你直接推荐', history=history)
        self.assert_recommendations(response, self.products)
        self.assertEqual(response['turn_action'], 'supplement')
        self.assertEqual(response['product_intent']['required']['categories'], [])
        self.assertEqual(response['product_intent']['preferred']['categories'], [])
        self.assertEqual(response['dialogue_state']['status'], 'completed')

    def test_saved_green_white_memory_remains_soft_and_red_still_qualifies(self):
        memory = {'id': 'synthetic-preference:1', 'preferences': {
            'categories': ['绿茶', '白茶'], 'brands': [], 'keywords': []}}
        response = self.invoke('你直接推荐',
            history=self.legacy_pending(memory=memory), memory=memory)
        self.assert_recommendations(response, self.products)
        intent = response['product_intent']
        self.assertEqual(intent['required']['categories'], [])
        self.assertEqual(intent['preferred']['categories'], ['绿茶', '白茶'])
        self.assertTrue(response['memory_used'])
        cards = response['recommendations']
        self.assertEqual(cards[-1]['category'], '红茶')
        for evidence in intent['evidence']:
            if evidence['field'].endswith('categories'):
                self.assertEqual(evidence['field'], 'preferred.categories')
                self.assertEqual(evidence['source'], 'MEMORY')
                self.assertEqual(evidence['source_id'], memory['id'])

    def test_delegation_preserves_price_and_exclusion_while_resolving_optional_category(self):
        message = '推荐商品，单价不超过40元，不要绿茶'
        purchase = RecommendationIntent(
            action='CLARIFY', required={'price_max': '40', 'price_basis': 'unit'},
            excluded={'categories': ['绿茶']}, missing_fields=['category'], evidence=[
                {'field': 'required.price_max', 'value': '40', 'source': 'CURRENT', 'quote': '40'},
                {'field': 'required.price_basis', 'value': 'unit', 'source': 'CURRENT', 'quote': '单价'},
                {'field': 'excluded.categories', 'value': '绿茶', 'source': 'CURRENT', 'quote': '绿茶'},
            ])
        response = self.invoke('你直接推荐', history=self.legacy_pending(
            purchase=purchase, message=message))
        self.assert_recommendations(response, ['白茶', '红茶'])
        self.assertEqual(response['product_intent']['required']['price_max'], '40.00')
        self.assertEqual(response['product_intent']['excluded']['categories'], ['绿茶'])

    def test_delegation_does_not_remove_a_real_budget_scope_question(self):
        purchase = RecommendationIntent(
            action='CLARIFY', required={'price_max': '400', 'price_basis': 'unknown'},
            missing_fields=['category', 'budget_scope'], evidence=[
                {'field': 'required.price_max', 'value': '400', 'source': 'CURRENT', 'quote': '400'},
            ])
        response = self.invoke('你直接推荐', history=self.legacy_pending(
            purchase=purchase, message='推荐400元的茶'))
        self.assertTrue(response['clarification_required'])
        self.assertEqual(response['diagnostics'], [])
        self.assertEqual(response['recommendations'], [])
        self.assertEqual(response['product_intent']['required']['price_max'], '400.00')
        self.assertEqual(response['product_intent']['missing_fields'], ['budget_scope'])
        self.assertEqual(response['tasks'][0]['status'], 'needs_clarification')
        self.assertIn('预算', response['answer'])
