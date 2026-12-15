"""An approximate amount must not become an exact integer-basket constraint."""
from unittest import TestCase

from .contracts import RecommendationIntent, validate_recommendation_intent
from .initial_purchase import normalize_planned_defaults
from .semantic_planning import plan_turn, response_state
from .planning import build_plan
from .budget_combinations import Candidate
from .bundle_optimizer import optimize_bundles
from . import test_initial_budget_evidence as fixtures


class ApproximateBudgetTests(TestCase):
    message = '我想买些乌龙茶，大概600块，给我推荐一下。'

    def purchase(self, scope='price', **proof):
        return RecommendationIntent(action='CLARIFY', required={
            scope + '_min': '600', scope + '_max': '600', 'currency': 'CNY',
            'categories': ['乌龙茶'], 'price_basis': 'total' if scope == 'budget' else 'unknown'},
            evidence=[dict(field='required.' + field, value=value, source='CURRENT', quote=quote)
                      for field, value, quote in (
                          ('categories', '乌龙茶', '乌龙茶'), ('currency', 'CNY', '600块'))]
            + [dict(field='required.' + field, value='600', source='CURRENT', quote='大概600块', **proof)
               for field in (scope + '_min', scope + '_max')])

    def test_recorded_first_plan_and_total_reply_keep_ceiling_without_an_exact_floor(self):
        raw = self.purchase()
        before = raw.model_dump()
        model = fixtures.EvidenceModel(raw)
        semantic, _, previous = plan_turn(model, self.message, [], None)
        self.assertIsNone(semantic.purchase.required.price_min)
        self.assertEqual(semantic.purchase.required.price_max, '600.00')
        self.assertEqual(model.calls, ['SemanticPlan'])
        plan = build_plan(semantic.requests, 'model', self.message, purchase=semantic.purchase)
        snapshot = response_state(semantic, {'product_intent': semantic.purchase.model_dump(),
            'task_plan': plan.model_dump(), 'tasks': [
                {'tool': 'recommend_products', 'status': 'needs_clarification'}]}, previous)
        for item in snapshot['purchase']['evidence']:
            item.update(source='CONTEXT', source_id='turn-1')
        history = [{'turn_id': 'turn-1', 'user_text': self.message, 'dialogue_state': snapshot}]
        total, _, _ = plan_turn(model, '总价', history, None)
        self.assertIsNone(total.purchase.required.budget_min)
        self.assertEqual(total.purchase.required.budget_max, '600.00')
        self.assertEqual(total.purchase.required.categories, ['乌龙茶'])
        self.assertEqual(total.purchase.required.currency, 'CNY')
        self.assertEqual(raw.model_dump(), before)

    def test_both_scope_groups_and_approximate_aliases_are_supported(self):
        for scope in ('price', 'budget'):
            for phrase in ('大概600块', '大约600块', '约600块', '预算约600块',
                           '600块左右', '600块上下', 'around 600块', 'approximately 600块'):
                raw = self.purchase(scope)
                for evidence in raw.evidence:
                    if evidence.field in ('required.' + scope + '_min', 'required.' + scope + '_max'):
                        evidence.quote = phrase
                result = normalize_planned_defaults(raw, '乌龙茶，' + phrase)
                self.assertIsNone(getattr(result.required, scope + '_min'), phrase)
                self.assertEqual(getattr(result.required, scope + '_max'), '600.00')
                self.assertEqual(result.required.price_basis, raw.required.price_basis)

    def test_true_floors_ranges_exact_targets_and_negations_are_preserved(self):
        for wording in ('至少600块', '最低600块', '不低于600块', '600块起', '600块以上',
                        '正好600块', '恰好600块', '刚好600块', '必须等于预算', '不能少一分',
                        '600至600块', '600到700块', '不要大概', 'at least', 'exactly', '一分不能少',
                        'not around', 'no less than', 'or above'):
            result = normalize_planned_defaults(self.purchase(), self.message + wording)
            self.assertEqual(result.required.price_min, '600.00', wording)
        for phrase in ('预算600块', '契约600块', '大概600块，还买2款'):
            raw = self.purchase()
            raw.evidence[-2].quote = raw.evidence[-1].quote = '600块'
            self.assertEqual(normalize_planned_defaults(raw, phrase).required.price_min, '600.00')

    def test_foreign_provenance_in_either_endpoint_is_never_cleaned_away(self):
        for endpoint in (-2, -1):
            for source, source_id in (('CONTEXT', 'foreign'), ('MEMORY', 'foreign'), ('CURRENT', 'foreign')):
                raw = self.purchase()
                raw.evidence[endpoint].source, raw.evidence[endpoint].source_id = source, source_id
                result = normalize_planned_defaults(raw, self.message)
                self.assertEqual(result.required.price_min, '600.00')
                self.assertEqual(result.evidence[endpoint].model_dump(), raw.evidence[endpoint].model_dump())
                with self.assertRaises(ValueError):
                    validate_recommendation_intent(result, self.message, [], None, branch_rules=False)

    def test_mismatched_missing_or_duplicate_proof_does_not_drop_floor(self):
        for broken in ('value', 'quote', 'missing', 'extra', 'range', 'other_scope'):
            raw = self.purchase()
            if broken == 'value':
                raw.evidence[-2].value = '700'
            elif broken == 'quote':
                raw.evidence[-2].quote = '未出现600块'
            elif broken == 'missing':
                raw.evidence.pop(-2)
            elif broken == 'extra':
                raw.evidence.append(raw.evidence[-2].model_copy(update={'source': 'CONTEXT', 'source_id': 'foreign'}))
            elif broken == 'range':
                raw.required.price_min = '500.00'
            else:
                raw.required.budget_max = '600.00'
            self.assertIsNotNone(normalize_planned_defaults(raw, self.message).required.price_min, broken)

    def test_fixture_two_skus_are_feasible_without_the_invented_exact_floor(self):
        candidates = [Candidate(1, 1, '乌龙茶', 6800, 120), Candidate(2, 2, '乌龙茶', 10800, 120)]
        exact = optimize_bundles(candidates, budget_cents=60000, minimum_cents=60000, categories=['乌龙茶'])
        self.assertFalse(exact['plans'])
        approximate = optimize_bundles(candidates, budget_cents=60000, categories=['乌龙茶'])
        self.assertTrue(approximate['plans'])
        prices = {candidate.sku_id: candidate.price_cents for candidate in candidates}
        for result in approximate['plans']:
            subtotal = sum(prices[sku] * q for sku, q in zip(result['sku_ids'], result['quantities']))
            self.assertGreater(subtotal, 0)
            self.assertLessEqual(subtotal, 60000)
