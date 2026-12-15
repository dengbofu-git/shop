"""Recorded synthetic package/count confusion cannot become a single-SKU filter."""
from copy import deepcopy
from unittest import TestCase

from .contracts import RecommendationIntent, validate_recommendation_intent
from .initial_purchase import normalize_planned_defaults
from .semantic_planning import plan_turn
from .task_repository import TaskContext
from . import test_task_binding as fixtures


class TaskPackageWordTests(TestCase):
    message = '重新推荐一套乌龙茶，总预算700元以内。'

    def purchase(self, quote='一套', **proof):
        return RecommendationIntent(action='SEARCH', required={
            'categories': ['乌龙茶'], 'composition': 'single', 'quantity_policy': 'automatic',
            'budget_max': '700.00', 'currency': 'CNY', 'price_basis': 'total'}, evidence=[
                {'field': field, 'value': value, 'source': 'CURRENT', 'quote': text}
                for field, value, text in (
                    ('required.categories', '乌龙茶', '乌龙茶'),
                    ('required.budget_max', '700', '700元以内'),
                    ('required.currency', 'CNY', '700元'),
                    ('required.price_basis', 'total', '总预算'))
            ] + [{'field': 'required.composition', 'value': 'single', 'source': 'CURRENT',
                   'quote': quote, **proof}])

    def test_recorded_new_task_plan_keeps_all_money_and_creates_without_a_repair_call(self):
        original = self.purchase()
        before = original.model_dump()
        model = fixtures.PlanningModel({'action': 'new_request', 'task_action': 'create',
            'standalone_question': self.message, 'requests': [{'kind': 'recommendation', 'quote': self.message}],
            'purchase': original.model_dump()})
        context = TaskContext()
        plan, _, _ = plan_turn(model, self.message, [], None, task_context=context)
        self.assertEqual(plan.task_action, 'create')
        self.assertEqual(context.binding.operation, 'create')
        self.assertEqual(plan.purchase.required.composition, 'unspecified')
        self.assertEqual(plan.purchase.required.budget_max, '700.00')
        self.assertEqual(plan.purchase.required.currency, 'CNY')
        self.assertEqual(plan.purchase.required.categories, ['乌龙茶'])
        self.assertFalse(any(e.field == 'required.composition' for e in plan.purchase.evidence))
        self.assertEqual(len(model.calls), 1)
        self.assertEqual(original.model_dump(), before)

    def test_only_literal_package_words_with_current_owned_proof_are_normalized(self):
        for quote in ('一套', '1套', '套餐', '整套', '这套', '套装', '组合装'):
            raw = self.purchase(quote)
            result = normalize_planned_defaults(raw, '重新推荐' + quote + '乌龙茶，总预算700元以内。')
            self.assertEqual(result.required.composition, 'unspecified', quote)
        for quote in ('一', '一套有两款', '并不存在的套餐'):
            raw = self.purchase(quote)
            result = normalize_planned_defaults(raw, self.message)
            self.assertEqual(result.required.composition, 'single', quote)

    def test_longer_current_quotes_of_the_same_bounded_request_are_normalized(self):
        for quote in ('一套乌龙茶', '重新推荐一套乌龙茶',
                      '一套乌龙茶，总预算700元以内', self.message):
            with self.subTest(quote=quote):
                raw = self.purchase(quote)
                before = raw.model_dump()
                result = normalize_planned_defaults(raw, self.message)
                self.assertEqual(result.required.composition, 'unspecified')
                self.assertFalse(any(e.field == 'required.composition' for e in result.evidence))
                self.assertEqual(result.required.budget_max, '700.00')
                self.assertEqual(result.required.categories, ['乌龙茶'])
                self.assertEqual(result.required.currency, 'CNY')
                self.assertEqual(validate_recommendation_intent(
                    result, self.message, [], None, branch_rules=False).required.composition, 'unspecified')
                self.assertEqual(raw.model_dump(), before)

    def test_long_quote_cannot_hide_constraints_inside_or_outside_the_quote(self):
        for wording in ('只要一款', '仅一款', '多款', '不同种', '不要混', '同一种',
                        '固定款数2款', '只准一个SKU', '只选同一类', '别混配'):
            message = self.message + wording
            for quote in ('一套乌龙茶', message):
                with self.subTest(wording=wording, quote=quote):
                    raw = self.purchase(quote)
                    result = normalize_planned_defaults(raw, message)
                    self.assertEqual(result.required.composition, 'single')
                    self.assertEqual(result.evidence[-1].model_dump(), raw.evidence[-1].model_dump())

    def test_long_quotes_with_forged_sources_or_unknown_surroundings_are_preserved(self):
        for proof in ({'source': 'CONTEXT', 'source_id': 'foreign-turn'},
                      {'source': 'MEMORY', 'source_id': 'foreign-memory'},
                      {'source_id': 'foreign-turn'}):
            raw = self.purchase(self.message, **proof)
            result = normalize_planned_defaults(raw, self.message)
            self.assertEqual(result.required.composition, 'single')
            self.assertEqual(result.evidence[-1].model_dump(), raw.evidence[-1].model_dump())
            with self.assertRaises(ValueError):
                validate_recommendation_intent(result, self.message, [], None, branch_rules=False)
        message = self.message + '按我说的方式搭配'
        for quote in ('一套', '一套乌龙茶', message):
            result = normalize_planned_defaults(self.purchase(quote), message)
            self.assertEqual(result.required.composition, 'single', quote)

    def test_explicit_single_multiple_or_other_composition_constraints_are_never_dropped(self):
        for wording in ('只要一款', '仅一款', '多款', '不同种', '不要混', '同一种',
                        '固定款数2款', '不同款', '单品', '只选一个商品'):
            raw = self.purchase()
            result = normalize_planned_defaults(raw, self.message + wording)
            self.assertEqual(result.required.composition, 'single', wording)
            self.assertEqual([e.model_dump() for e in result.evidence if e.field == 'required.composition'],
                             [e.model_dump() for e in raw.evidence if e.field == 'required.composition'])

    def test_real_single_and_multiple_evidence_still_validates(self):
        for composition, text in (('single', '只要一款'), ('single', '仅一款'), ('multiple', '多款')):
            raw = self.purchase(text)
            raw.required.composition = composition
            raw.evidence[-1].value = composition
            message = self.message + text
            result = normalize_planned_defaults(raw, message)
            self.assertEqual(result.required.composition, composition)
            self.assertEqual(validate_recommendation_intent(result, message, [], None, branch_rules=False)
                             .required.composition, composition)

    def test_foreign_or_historical_composition_provenance_is_left_for_rejection(self):
        for proof in ({'source': 'CONTEXT', 'source_id': 'foreign-turn'},
                      {'source': 'MEMORY', 'source_id': 'foreign-memory'},
                      {'source_id': 'foreign-turn'}):
            raw = self.purchase(**proof)
            result = normalize_planned_defaults(raw, self.message)
            self.assertEqual(result.required.composition, 'single')
            self.assertEqual(result.evidence[-1].model_dump(), raw.evidence[-1].model_dump())
            with self.assertRaises(ValueError):
                validate_recommendation_intent(result, self.message, [], None, branch_rules=False)
        # Context chains are not legal for a composition field at schema entry.
        with self.assertRaises(ValueError):
            self.purchase(context_turn_id='foreign-turn')

    def test_exclusions_explicit_quantity_and_count_are_preserved(self):
        raw = self.purchase()
        raw.excluded.categories = ['绿茶']
        raw.required.quantity_per_product = 3
        raw.required.distinct_count = 2
        raw.evidence += [
            {'field': 'excluded.categories', 'value': '绿茶', 'source': 'CURRENT', 'quote': '不要绿茶'},
            {'field': 'required.quantity_per_product', 'value': '3', 'source': 'CURRENT', 'quote': '每款3件'},
            {'field': 'required.distinct_count', 'value': '2', 'source': 'CURRENT', 'quote': '2款'}]
        raw = RecommendationIntent.model_validate(raw.model_dump())
        before = deepcopy(raw.model_dump())
        result = normalize_planned_defaults(raw, self.message + '不要绿茶，每款3件，总共2款')
        self.assertEqual(result.required.quantity_per_product, 3)
        self.assertEqual(result.required.distinct_count, 2)
        self.assertEqual(result.excluded.categories, ['绿茶'])
        self.assertEqual(result.required.composition, 'single')
        self.assertEqual(raw.model_dump(), before)
