"""Focused navigation is a local result, independent of business pagination."""
from unittest import TestCase
from unittest.mock import Mock, patch

from .planning import IntentRequest, build_plan, explicit_requests, validate_plan
from .semantic_planning import DialogueState, plan_turn, response_state
from .execution import execute_plan
from .test_semantic_planning import PlanModel


class FocusedNavigationTests(TestCase):
    def plan(self, message, history=None):
        return plan_turn(None, message, history or [], None)[0]

    def test_explicit_browse_targets_are_ordered_and_deduplicated(self):
        message = '打开商品采购页和订单中心，再给商品采购入口'
        semantic = self.plan(message)
        plan = build_plan(semantic.requests, 'rules', message)
        self.assertEqual([s.navigation_target for s in plan.steps], ['buyer_products', 'buyer_orders'])
        self.assertEqual([s.tool for s in plan.steps], ['show_navigation', 'show_navigation'])

    def test_complete_browser_negation_does_not_swallow_independent_target(self):
        plan = self.plan('不要查看全部订单，打开商品采购页')
        self.assertEqual([(r.kind, r.navigation_target) for r in plan.requests], [('navigation', 'buyer_products')])

    def test_fact_all_is_not_full_browsing(self):
        for message in ('查这笔订单的全部状态', '不要看全部，查第二笔'):
            with self.subTest(message=message):
                semantic = self.plan(message)
                self.assertEqual(semantic.requests[0].kind, 'after_sales')
                self.assertIn(semantic.requests[0].order_query.selector.type, ('selected', 'position'))

    def test_plain_date_query_is_recent_summary(self):
        semantic = self.plan('查看近七天的订单')
        self.assertEqual(semantic.requests[0].order_query.selector.type, 'recent')

    def test_latest_controlled_result_defines_more_not_pending_task(self):
        history = [{'turn_id': 't1', 'result_domains': ['orders']},
                   {'turn_id': 't2', 'result_domains': ['products'],
                    'dialogue_state': DialogueState(status='pending', task='after_sales').model_dump()}]
        self.assertEqual(self.plan('下一页', history).requests[0].navigation_target, 'buyer_products')

    def test_unclear_latest_turn_never_resurrects_older_focus(self):
        for domains in ([], ['knowledge'], ['orders', 'products']):
            history = [{'turn_id': 't1', 'result_domains': ['orders']}, {'turn_id': 't2', 'result_domains': domains}]
            self.assertTrue(self.plan('更多', history).needs_clarification)

    def test_explicit_domain_wins_over_latest_result(self):
        history = [{'turn_id': 't1', 'result_domains': ['products']}]
        self.assertEqual(self.plan('更多订单', history).requests[0].navigation_target, 'buyer_orders')

    def test_order_parameter_errors_only_clarify_the_order_task(self):
        for message in ('查2月30日订单，顺便打开商品采购页',
                        '查第四笔订单，顺便打开商品采购页',
                        '查第二笔和第三笔订单，顺便打开商品采购页'):
            with self.subTest(message=message):
                semantic = self.plan(message)
                self.assertEqual([r.kind for r in semantic.requests], ['clarification', 'navigation'])
                self.assertFalse(semantic.needs_clarification)
                self.assertTrue(semantic.requests[0].clarification_question)

    def test_local_navigation_survives_exhausted_external_budget(self):
        message = '查看更多订单'
        plan = build_plan(self.plan(message).requests, 'rules', message)
        results = execute_plan(plan, {}, budget_seconds=0)
        self.assertEqual(results[0].status, 'success')
        self.assertEqual(results[0].data['actions'], [{'type': 'navigate', 'target': 'buyer_orders'}])

    def test_navigation_slots_are_strict(self):
        for slots in ({'navigation_target': 'https://evil.invalid'}, {'navigation_target': 'buyer_orders', 'limit': 2},
                      {'navigation_target': 'buyer_orders', 'order_query': {}}, {}):
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                build_plan([IntentRequest(kind='navigation', quote='订单中心', **slots)], 'rules', '订单中心')
        with self.assertRaises(ValueError):
            build_plan([IntentRequest(kind='question_answering', quote='介绍绿茶', navigation_target='buyer_products')], 'rules', '')

    def test_navigation_and_order_query_preserve_recommendation_snapshot(self):
        previous = DialogueState(status='completed', task='recommendation', purchase={'action': 'SEARCH'}, request='推荐绿茶')
        for message in ('打开订单中心', '查看最近订单', '介绍绿茶'):
            with self.subTest(message=message):
                semantic = self.plan(message)
                self.assertEqual(response_state(semantic, {}, previous), previous.model_dump())

    def test_no_pagination_dialogue_slots(self):
        self.assertNotIn('order_query', DialogueState.model_fields)
        self.assertNotIn('order_has_more', DialogueState.model_fields)

    def test_knowledge_all_and_new_recommendation_are_not_navigation(self):
        for message, kind in [('介绍全部茶类', 'question_answering'), ('再推荐两款绿茶', 'recommendation')]:
            self.assertEqual([r.kind for r in explicit_requests(message)], [kind])

    def test_two_independent_order_queries_are_local_clarification(self):
        semantic = self.plan('查第二笔订单，再查最近订单，打开商品采购页')
        self.assertEqual([r.kind for r in semantic.requests], ['clarification', 'navigation'])

    def test_order_and_navigation_without_punctuation_remain_independent(self):
        semantic = self.plan('查第二笔并打开商品采购页')
        self.assertEqual([r.kind for r in semantic.requests], ['after_sales', 'navigation'])
        self.assertEqual(semantic.requests[0].order_query.selector.position, 2)

    def test_supplement_with_navigation_keeps_pending_purchase(self):
        from .test_semantic_planning import SemanticPlanningTests
        history = SemanticPlanningTests().history()
        message = '美元，打开订单中心'
        model = PlanModel({'action': 'supplement', 'standalone_question': '美元',
            'requests': [{'kind': 'recommendation', 'quote': '美元'}],
            'purchase': {'action': 'SEARCH', 'required': {'currency': 'USD'}, 'evidence': [
                {'field': 'required.currency', 'value': 'USD', 'source': 'CURRENT', 'quote': '美元'}]}})
        semantic, _, _ = plan_turn(model, message, history, None)
        self.assertEqual(semantic.action, 'supplement')
        self.assertEqual([r.kind for r in semantic.requests], ['recommendation', 'navigation'])
        self.assertEqual(semantic.purchase.required.currency, 'USD')
        self.assertEqual(semantic.purchase.required.categories, ['绿茶'])

    def test_final_response_pure_navigation_needs_no_model_or_data(self):
        from .workflow import navigation_result
        previous = DialogueState(status='pending', task='recommendation', purchase={'action': 'CLARIFY',
            'missing_fields': ['budget_scope']}, request='推荐绿茶')
        history = [{'turn_id': 't1', 'result_domains': [], 'dialogue_state': previous.model_dump()}]
        response = navigation_result('打开商品采购页和订单中心', history)['response']
        self.assertEqual(response['actions'], [{'type': 'navigate', 'target': 'buyer_products'},
                                               {'type': 'navigate', 'target': 'buyer_orders'}])
        self.assertEqual(response['dialogue_state'], previous.model_dump())
        self.assertNotIn('order_result', response)
        self.assertFalse(response['compliance_blocked'])

    def test_navigation_fast_path_does_not_take_purchase_supplements(self):
        from .workflow import navigation_result
        self.assertIsNone(navigation_result('美元，打开订单中心', []))

    def test_result_entrances_follow_real_results_and_deduplicate(self):
        from .navigation import result_actions
        def result(tool, status='success', **data):
            return {'tool': tool, 'status': status, 'data': data}
        results = [result('recommend_bundle'), result('show_navigation', actions=[{'type': 'navigate', 'target': 'buyer_products'}]),
                   result('get_order_status', query={'selector': {'type': 'recent'}})]
        self.assertEqual(result_actions(results), [{'type': 'navigate', 'target': 'buyer_products'},
                                                   {'type': 'navigate', 'target': 'buyer_orders'}])
        self.assertEqual(result_actions([result('get_order_status', 'error')]), [])
        self.assertEqual(result_actions([result('get_order_status', query={'selector': {'type': 'selected'}})]), [])

    def test_local_navigation_follows_a_business_error(self):
        from .execution import ToolResult
        message = '查看最近订单，打开商品采购页'
        plan = build_plan(self.plan(message).requests, 'rules', message)
        def fail(step, completed):
            raise RuntimeError('unavailable')
        results = execute_plan(plan, {'get_order_status': fail})
        self.assertEqual([r.status for r in results], ['error', 'success'])
        self.assertEqual(results[1].data['actions'][0]['target'], 'buyer_products')

    def test_bad_order_date_keeps_recommendation_and_navigation(self):
        semantic = self.plan('查2月30日订单，推荐绿茶，打开商品采购页')
        self.assertEqual([r.kind for r in semantic.requests], ['clarification', 'recommendation', 'navigation'])
        self.assertEqual(semantic.purchase.required.categories, ['绿茶'])
        self.assertFalse(semantic.needs_clarification)

    def test_shipping_history_only_clarifies_order_subtask(self):
        semantic = self.plan('查这笔订单昨天发货了吗，打开商品采购页')
        self.assertEqual([r.kind for r in semantic.requests], ['clarification', 'navigation'])
        self.assertFalse(semantic.needs_clarification)

    def test_global_compliance_block_suppresses_navigation_actions(self):
        from langchain_core.runnables import RunnableLambda
        from .workflow import build_graph, ComplianceVerdict
        from .execution import ToolResult
        model = Mock()
        model.with_structured_output.return_value = RunnableLambda(
            lambda prompt: ComplianceVerdict(safe=False, revised_answer='不可发布'))
        def factory(state):
            return {'introduce_tea': lambda step, done: ToolResult(step_id=step.id, tool=step.tool,
                status='success', data={'answer': '未经校验的知识回答'})}
        with patch('support_ai.cost_control.option', side_effect=lambda name, default: default):
            response = build_graph(model, tool_factory=factory).invoke({'message': '打开订单中心，介绍绿茶'})['response']
        self.assertTrue(response['compliance_blocked'])
        self.assertNotIn('actions', response)

    def test_navigation_before_unpunctuated_order_does_not_swallow_query(self):
        from .workflow import navigation_result
        for message in ('打开订单中心并查第二笔', '打开商品采购页然后查我的订单'):
            with self.subTest(message=message):
                self.assertIsNone(navigation_result(message, []))
                semantic = self.plan(message)
                self.assertEqual([r.kind for r in semantic.requests], ['navigation', 'after_sales'])

    def test_unrecognized_independent_predicate_cannot_take_navigation_fast_path(self):
        from .workflow import navigation_result
        self.assertIsNone(navigation_result('给我订单中心入口并告诉我为什么没发货', []))

    def test_postposed_shared_denial_does_not_generate_navigation(self):
        from .workflow import navigation_result
        for message in ('订单中心和商品采购页都不要打开', '订单中心不要打开',
                        '不要打开订单中心和商品采购页', '不要再打开订单中心'):
            with self.subTest(message=message):
                self.assertEqual(explicit_requests(message), [])
                self.assertIsNone(navigation_result(message, []))
