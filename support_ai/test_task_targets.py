"""Literal multi-task mutation guard; no database or model calls."""
from unittest import TestCase

from .task_targets import TASK_TARGET_QUESTION, task_target_clarification


class TaskTargetTests(TestCase):
    def test_guard_precedes_a_model_that_would_drop_the_second_task(self):
        from .test_task_binding import TaskBindingTests, PlanningModel
        from .semantic_planning import plan_turn
        fixtures = TaskBindingTests()
        context = fixtures.context()
        for row in context.directory:
            row['conditions'] = context.records[row['ref']].state.purchase.required.model_dump()
        message = '把红茶那套每盒预算改成400元，同时把白茶那套每盒预算改成600元。'
        model = PlanningModel(fixtures.proposal(message, purchase={'action': 'SEARCH',
            'required': {'price_max': '400'}, 'evidence': [
                {'field': 'required.price_max', 'value': '400', 'source': 'CURRENT', 'quote': '400元'}]}))
        plan, source, _ = plan_turn(model, message, [], None, task_context=context)
        self.assertEqual((source, plan.task_action), ('rules', 'clarify'))
        self.assertTrue(plan.needs_clarification)
        self.assertFalse(model.calls)
        self.assertIsNone(context.binding)
        self.assertEqual(context.records['T1'].state.purchase.required.price_max, '300.00')
        self.assertEqual(context.records['T2'].state.purchase.required.price_max, '800.00')

    def directory(self):
        return [
            {'ref': 'T1', 'title': '日常红茶推荐', 'status': 'completed', 'conditions': {'categories': ['红茶']}},
            {'ref': 'T2', 'title': '送礼白茶推荐', 'status': 'pending', 'conditions': {'categories': ['白茶']}},
        ]

    def test_two_explicit_budget_mutations_require_clarification(self):
        for message in (
            '把红茶那套的整套预算改成400元，同时把白茶那套的整套预算改成600元。',
            '把红茶那套预算改成400元并把白茶那套预算改成600元',
            '将那套红茶预算调整到400元；将那套白茶预算调整到600元',
            '取消红茶那套，同时取消白茶那套',
            '把红茶那套取消，把白茶那套取消',
            '取消白茶那套，然后把红茶那套预算改成400元',
            '把“日常红茶推荐”改为400元，同时取消“送礼白茶推荐”',
        ):
            with self.subTest(message=message):
                self.assertEqual(task_target_clarification(message, self.directory()), TASK_TARGET_QUESTION)

    def test_one_target_repeated_across_clauses_remains_one_task(self):
        message = '把红茶那套预算改成400元，同时把红茶那套数量改成2件'
        self.assertIsNone(task_target_clarification(message, self.directory()))

    def test_replacement_category_is_not_a_second_task(self):
        for message in (
            '把红茶那套改成白茶，同时预算改600元',
            '把红茶那套改成白茶那套，同时预算改600元',
            '把红茶那套换成白茶，预算改成600元',
        ):
            with self.subTest(message=message):
                self.assertIsNone(task_target_clarification(message, self.directory()))

    def test_preservation_of_another_task_is_not_a_mutation(self):
        for message in (
            '取消白茶那套，红茶那套保留',
            '把白茶那套取消，红茶保留',
            '红茶那套保持不变，白茶那套预算改成600元',
        ):
            with self.subTest(message=message):
                self.assertIsNone(task_target_clarification(message, self.directory()))

    def test_negated_changes_do_not_count(self):
        for message in (
            '不要取消白茶那套，红茶那套预算改成400元',
            '不要把白茶那套取消，红茶那套预算改成400元',
            '白茶那套不需要修改，红茶那套预算改成400元',
            '先别取消白茶那套，但红茶那套取消',
            '不用调整白茶那套，并把红茶那套预算改成400元',
        ):
            with self.subTest(message=message):
                self.assertIsNone(task_target_clarification(message, self.directory()))

    def test_comparison_and_new_purchase_are_not_task_mutations(self):
        for message in (
            '介绍红茶那套和白茶那套的加工区别',
            '比较日常红茶推荐和送礼白茶推荐',
            '另外推荐红茶和白茶，各400元',
            '先看看红茶那套，再介绍白茶那套',
        ):
            with self.subTest(message=message):
                self.assertIsNone(task_target_clarification(message, self.directory()))

    def test_same_category_target_ambiguity_requires_selection(self):
        directory = self.directory()
        directory.append({'ref': 'T3', 'title': '另一套红茶', 'status': 'completed',
                          'conditions': {'categories': ['红茶']}})
        self.assertEqual(task_target_clarification('把红茶那套预算改成400元', directory), TASK_TARGET_QUESTION)
        self.assertIsNone(task_target_clarification('把“日常红茶推荐”的预算改成400元', directory))

    def test_exact_quoted_titles_preserve_internal_punctuation_and_action_words(self):
        directory = self.directory()
        directory[0]['title'] = '调整口味，红茶并白茶的组合'
        message = '把“调整口味，红茶并白茶的组合”的预算改成400元，同时取消“送礼白茶推荐”'
        self.assertEqual(task_target_clarification(message, directory), TASK_TARGET_QUESTION)

    def test_inactive_and_unknown_targets_are_left_to_existing_validation(self):
        directory = self.directory()
        directory[1]['status'] = 'cancelled'
        self.assertIsNone(task_target_clarification('取消红茶那套，同时取消白茶那套', directory))
        self.assertIsNone(task_target_clarification('取消红茶那套，同时取消绿茶那套', self.directory()))

    def test_guard_is_bounded_and_does_not_mutate_directory(self):
        from copy import deepcopy
        directory = self.directory()
        before = deepcopy(directory)
        self.assertIsNone(task_target_clarification('取消红茶那套', directory))
        self.assertEqual(directory, before)
        self.assertIsNone(task_target_clarification('a' * 1001, directory))
        self.assertIsNone(task_target_clarification('取消红茶那套', None))
