"""Regression for a missed, already retrieved subanswer in a cultural comparison."""

import json
from unittest import TestCase

from langchain_core.runnables import RunnableLambda

from .cost_control import ModelBudgetExceeded
from .grounding import GroundingCoverageReview, GroundingReview, KnowledgeDraft, generate_grounded_answer


QUESTION = '土耳其和沙特的饮茶习俗有什么区别？正式待客时，两地分别先上茶还是先上咖啡？'
TURKIYE = {
    'source_title': 'Go Türkiye',
    'text': 'Go Türkiye describes black tea as an everyday drink in Türkiye and a sign of friendship, hospitality, and courtesy.',
}
SAUDI_ARABIA = {
    'source_title': 'Saudipedia',
    'text': 'Saudipedia describes coffee followed by tea as part of Saudi hospitality etiquette, with tea sometimes served later when lunch or dinner is part of the occasion.',
}
TURKIYE_CLAIM = '土耳其日常喝红茶，也用红茶表示友好和待客。'
SAUDI_CLAIM = '沙特的待客礼仪包括先上咖啡、随后上茶。'


def claim(text, source_id, evidence):
    return {'text': text, 'citations': [{'source_id': source_id, 'quote': evidence['text']}]}


def serving_order_target(target, subject):
    if subject not in str(target.get('subject', '')):
        return False
    requirement = ' '.join(str(value) for key, value in target.items() if key not in ('id', 'subject'))
    return any(term in requirement for term in ('顺序', '先后', '先上', '咖啡', 'serving_order'))


class CoverageModel:
    def __init__(self, *, supplemental_error=None, error_stage='draft',
                 initial_saudi=False, invalid_saudi_quote=False, scan_limited=False):
        self.supplemental_error = supplemental_error
        self.error_stage = error_stage
        self.initial_saudi = initial_saudi
        self.invalid_saudi_quote = invalid_saudi_quote
        self.scan_limited = scan_limited
        self.drafts = []
        self.reviews = []

    def with_structured_output(self, schema):
        def invoke(prompt):
            payload = json.loads(prompt.to_messages()[-1].content)
            if schema is KnowledgeDraft:
                self.drafts.append(payload)
                if len(self.drafts) == 1:
                    claims = [claim(TURKIYE_CLAIM, 'e1', TURKIYE)]
                    if self.initial_saudi:
                        claims.append(claim(SAUDI_CLAIM, 'e2', SAUDI_ARABIA))
                    return {'claims': claims}
                if len(self.drafts) > 2:
                    raise AssertionError('The supplement must be bounded to one draft')
                if self.supplemental_error is not None and self.error_stage == 'draft':
                    raise self.supplemental_error
                return {'claims': [claim(SAUDI_CLAIM, 'e2', SAUDI_ARABIA)]}
            if schema is GroundingCoverageReview:
                self.reviews.append(payload)
                if self.scan_limited and payload['scan_targets']:
                    raise ModelBudgetExceeded('Full evidence scan exceeds the remaining budget')
                if (len(self.reviews) > 1 and self.supplemental_error is not None
                        and self.error_stage == 'review'):
                    raise self.supplemental_error
                targets = payload['coverage_targets']
                saudi_ids = [target['id'] for target in targets if '沙特' in str(target.get('subject', ''))]
                turkiye_ids = [target['id'] for target in targets if '土耳其' in str(target.get('subject', ''))
                               and not serving_order_target(target, '土耳其')]
                verdicts = []
                for row in payload['claims']:
                    ids = saudi_ids if row['text'] == SAUDI_CLAIM else turkiye_ids
                    verdicts.append({'claim_id': row['claim_id'], 'supported': True, 'standalone': True,
                                     'relevant': True, 'covered_targets': ids})
                evidence = []
                if payload.get('scan_targets'):
                    for target in targets:
                        if '沙特' in str(target.get('subject', '')):
                            quote = SAUDI_ARABIA['text']
                            if self.invalid_saudi_quote:
                                quote = quote.replace('coffee followed by tea', 'coffee always followed by tea')
                            status, citations = 'supported', [{'source_id': 'e2', 'quote': quote}]
                        elif serving_order_target(target, '土耳其'):
                            status, citations = 'not_found', []
                        else:
                            status, citations = 'supported', [{'source_id': 'e1', 'quote': TURKIYE['text']}]
                        evidence.append({'id': target['id'], 'status': status, 'citations': citations})
                return {'verdicts': verdicts, 'target_evidence': evidence}
            if schema is GroundingReview:
                # The old path verifies the broad claim but cannot detect that
                # the requested serving order was never answered.
                return {'verdicts': [{'claim_id': row['claim_id'], 'supported': True, 'standalone': True,
                                      'relevant': True} for row in payload['claims']]}
            raise AssertionError(f'Unexpected model schema: {schema}')

        return RunnableLambda(invoke)


class AnswerCoverageTests(TestCase):
    def test_scan_budget_denial_keeps_review_of_cited_claims(self):
        model = CoverageModel(scan_limited=True)

        result, _ = generate_grounded_answer(model, QUESTION, [TURKIYE, SAUDI_ARABIA])

        self.assertEqual([row['text'] for row in result['grounding']['claims']], [TURKIYE_CLAIM])
        self.assertEqual(len(model.drafts), 1)
        self.assertEqual(len(model.reviews), 2)
        self.assertFalse(model.reviews[1]['scan_targets'])
        self.assertEqual(model.reviews[1]['sources'], [{'source_id': 'e1', 'text': TURKIYE['text']}])
        self.assertTrue(all('未能核实' in line for line in result['evidence_limitations']))

    def test_each_subject_keeps_its_own_requested_facet(self):
        from .retry_decision import answer_targets

        self.assertEqual(answer_targets('绿茶怎么冲泡，红茶怎么制作？'),
                         [('green_tea', 'brewing', ''), ('black_tea', 'processing', '')])

    def test_complete_initial_comparison_requires_no_second_draft(self):
        model = CoverageModel(initial_saudi=True)

        result, sources = generate_grounded_answer(
            model, '土耳其和沙特的饮茶习俗有什么区别？', [TURKIYE, SAUDI_ARABIA])

        self.assertEqual([row['text'] for row in result['grounding']['claims']], [TURKIYE_CLAIM, SAUDI_CLAIM])
        self.assertEqual(result['grounding']['status'], 'verified')
        self.assertEqual(result['evidence_limitations'], [])
        self.assertEqual({source['title'] for source in sources}, {'Go Türkiye', 'Saudipedia'})
        self.assertEqual(len(model.drafts), 1)
        self.assertEqual(len(model.reviews), 1)

    def test_invalid_target_quote_cannot_trigger_supplement_or_establish_absence(self):
        model = CoverageModel(invalid_saudi_quote=True)

        result, sources = generate_grounded_answer(model, QUESTION, [TURKIYE, SAUDI_ARABIA])

        self.assertEqual([row['text'] for row in result['grounding']['claims']], [TURKIYE_CLAIM])
        self.assertEqual([source['title'] for source in sources], ['Go Türkiye'])
        self.assertEqual(result['grounding']['status'], 'partial')
        saudi_limits = [line for line in result['evidence_limitations'] if '沙特' in line]
        self.assertTrue(saudi_limits, result['evidence_limitations'])
        self.assertRegex(' '.join(saudi_limits), r'未能核实|尚未核实|待核实')
        self.assertNotRegex(' '.join(saudi_limits), r'资料不足|未找到|没有(?:直接)?资料|缺少(?:直接)?资料')
        self.assertEqual(len(model.drafts), 1)
        self.assertEqual(len(model.reviews), 1)

    def test_yellowing_timing_is_distinct_from_general_processing(self):
        from .retry_decision import PROCESS_TIMING, addresses_focus, answer_targets

        targets = answer_targets('白茶和黄茶在制作工艺上有什么不同？请给出黄茶闷黄的温度范围和时长。')

        self.assertIn(('white_tea', 'processing', ''), targets)
        self.assertIn(('yellow_tea', 'processing', ''), targets)
        self.assertIn(('yellow_tea', 'processing', PROCESS_TIMING), targets)
        self.assertNotIn(('white_tea', 'processing', PROCESS_TIMING), targets)
        self.assertFalse(addresses_focus('Yellow tea processing includes a yellowing stage and drying.', PROCESS_TIMING))
        self.assertFalse(addresses_focus('闷黄温度偏高，持续20分钟。', PROCESS_TIMING))
        self.assertTrue(addresses_focus('闷黄温度为40–45℃，持续20分钟。', PROCESS_TIMING))

    def test_recovers_saudi_serving_order_from_retrieved_evidence_and_keeps_prior_claim(self):
        model = CoverageModel()

        result, sources = generate_grounded_answer(model, QUESTION, [TURKIYE, SAUDI_ARABIA])

        self.assertEqual([row['text'] for row in result['grounding']['claims']], [TURKIYE_CLAIM, SAUDI_CLAIM])
        self.assertIn(TURKIYE_CLAIM, result['answer'])
        self.assertIn(SAUDI_CLAIM, result['answer'])
        limitations = result['evidence_limitations']
        self.assertEqual(len(limitations), 1)
        self.assertRegex(limitations[0], r'土耳其.*(?:顺序|先后).*资料不足')
        self.assertFalse(any('沙特' in line for line in limitations), limitations)
        self.assertEqual(result['grounding']['status'], 'partial')
        self.assertEqual({source['title'] for source in sources}, {'Go Türkiye', 'Saudipedia'})
        self.assertEqual(len(model.drafts), 2)
        self.assertEqual(len(model.reviews), 2)
        first_review, second_review = model.reviews
        self.assertIn({'source_id': 'e2', 'text': SAUDI_ARABIA['text']}, first_review['sources'])
        self.assertTrue(first_review['scan_targets'])
        self.assertFalse(second_review['scan_targets'])
        targets = first_review['coverage_targets']
        self.assertTrue(any(serving_order_target(target, '土耳其') for target in targets), targets)
        self.assertTrue(any(serving_order_target(target, '沙特') for target in targets), targets)
        self.assertTrue(model.drafts[1]['supplement'])
        supplemental_targets = model.drafts[1]['coverage_targets']
        self.assertTrue(supplemental_targets)
        self.assertTrue(all('沙特' in target['subject'] for target in supplemental_targets), supplemental_targets)
        self.assertEqual(model.drafts[1]['evidence'], [{'source_id': 'e2', 'text': SAUDI_ARABIA['text']}])
        self.assertEqual(second_review['coverage_targets'], supplemental_targets)

    def test_supplement_failure_or_budget_denial_retains_verified_claim_and_reports_incomplete(self):
        for error, stage in ((TimeoutError('supplement unavailable'), 'draft'),
                             (ModelBudgetExceeded('remaining model budget'), 'draft'),
                             (ValueError('invalid structured response'), 'draft'),
                             (TimeoutError('supplement review unavailable'), 'review')):
            with self.subTest(error=type(error).__name__, stage=stage):
                model = CoverageModel(supplemental_error=error, error_stage=stage)

                result, sources = generate_grounded_answer(model, QUESTION, [TURKIYE, SAUDI_ARABIA])

                self.assertEqual([row['text'] for row in result['grounding']['claims']], [TURKIYE_CLAIM])
                self.assertIn(TURKIYE_CLAIM, result['answer'])
                self.assertNotIn(SAUDI_CLAIM, result['answer'])
                self.assertEqual(result['grounding']['status'], 'partial')
                self.assertEqual([source['title'] for source in sources], ['Go Türkiye'])
                saudi_limits = [line for line in result['evidence_limitations'] if '沙特' in line]
                self.assertTrue(saudi_limits, result['evidence_limitations'])
                self.assertRegex(' '.join(saudi_limits), r'未能核实|尚未核实|待核实')
                self.assertNotRegex(' '.join(saudi_limits), r'资料不足|未找到|没有(?:直接)?资料|缺少(?:直接)?资料')
                self.assertLessEqual(len(model.drafts), 2)
                self.assertLessEqual(len(model.reviews), 2)
