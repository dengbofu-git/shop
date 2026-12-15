"""Verify that only answer claims with a source can clear a semantic gap."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

from django.test import SimpleTestCase
from langchain_core.runnables import RunnableLambda

from .business_grounding import make_answer_block, needs_model_review
from .grounding import COVERAGE_PENDING, INSUFFICIENT, GroundingCoverageReview, KnowledgeDraft
from .planning import TaskStep
from .tool_services import create_tool_handlers


QUESTION = '红茶和乌龙茶的制作工艺有什么区别？'
GAP = f'{COVERAGE_PENDING}:oolong_tea:processing'
LIMITATION = '关于乌龙茶的加工，本次资料不足以核实。'
RED_LIMITATION = '关于红茶的加工，本次资料不足以核实。'
RED = {'text': '红茶与乌龙茶的加工工艺不同。红茶的工艺包含揉捻和干燥。', 'source_title': '加工资料'}
OOLONG = {'text': '乌龙茶的加工工序包含做青和焙火。', 'source_title': '工艺资料'}


def claim(source, source_id, text):
    return {'text': text, 'citations': [{'source_id': source_id, 'quote': source['text']}]}


class ScriptedModel:
    def __init__(self, drafts, annotate, *, not_found=()):
        self.drafts = drafts
        self.annotate = annotate
        self.not_found = not_found
        self.calls = []

    def with_structured_output(self, schema):
        def invoke(prompt):
            payload = json.loads(prompt.to_messages()[-1].content)
            self.calls.append((schema, payload))
            if schema is KnowledgeDraft:
                return {'claims': self.drafts}
            if schema is GroundingCoverageReview:
                targets = {row['subject']: row['id'] for row in payload['coverage_targets']}
                return {'verdicts': [dict(claim_id=row['claim_id'], standalone=True, relevant=True,
                                          **self.annotate(row, targets)) for row in payload['claims']],
                        'target_evidence': [{'id': targets[subject], 'status': 'not_found', 'citations': []}
                                            for subject in self.not_found if payload.get('scan_targets')]}
            raise AssertionError('Unexpected model stage')
        return RunnableLambda(invoke)


class SemanticCoverageTests(SimpleTestCase):
    def run_question(self, model, evidence, notes):
        access = SimpleNamespace(search=Mock(return_value=evidence), scoped_search=Mock(), notes=lambda: notes)
        handlers = create_tool_handlers(model, None, QUESTION, QUESTION, [], {}, data_access=access)
        step = TaskStep(id='s1', intent='question_answering', tool='introduce_tea', request=QUESTION)
        response = handlers[step.tool](step, {}).model_dump()
        access.search.assert_called_once_with(QUESTION)
        access.scoped_search.assert_not_called()
        return response

    def test_single_sided_claim_stays_partial_even_if_reviewer_misassigns_target(self):
        red_claim = claim(RED, 'e1', '红茶的工艺包含揉捻和干燥。')
        model = ScriptedModel([red_claim], lambda row, targets: {
            'supported': True, 'covered_targets': [targets['红茶'], targets['乌龙茶']]}, not_found=('乌龙茶',))
        response = self.run_question(model, [RED], [GAP, f'{COVERAGE_PENDING}:white_tea:processing', GAP])
        data = response['data']
        self.assertEqual(data['grounding']['status'], 'partial')
        self.assertEqual(data['grounding']['rejected_count'], 0)
        self.assertEqual(data['evidence_limitations'], [LIMITATION])
        self.assertEqual(response['unmet_requirements'], [LIMITATION])
        self.assertIn(red_claim['text'], data['answer'])
        self.assertIn(LIMITATION, make_answer_block(response)['text'])
        self.assertNotIn(COVERAGE_PENDING, str(response))
        self.assertFalse(needs_model_review([response]))
        self.assertEqual([schema for schema, _ in model.calls], [KnowledgeDraft, GroundingCoverageReview])

    def test_pending_target_clears_only_after_an_accepted_cited_claim(self):
        red_claim = claim(RED, 'e1', '红茶的工艺包含揉捻和干燥。')
        oolong_claim = claim(OOLONG, 'e2', OOLONG['text'])
        for supported in (False, True):
            with self.subTest(supported=supported):
                def annotate(row, targets):
                    return ({'supported': supported, 'covered_targets': [targets['乌龙茶']]} if row['claim_id'] == 'c2'
                            else {'supported': True, 'covered_targets': [targets['红茶']]})

                model = ScriptedModel([red_claim, oolong_claim], annotate)
                data = self.run_question(model, [RED, OOLONG], [GAP])['data']
                if supported:
                    self.assertEqual(data['evidence_limitations'], [])
                else:
                    self.assertEqual(len(data['evidence_limitations']), 1)
                    self.assertIn('乌龙茶', data['evidence_limitations'][0])
                    self.assertNotIn('资料不足', data['evidence_limitations'][0])
                self.assertEqual(data['grounding']['status'], 'verified' if supported else 'partial')
                self.assertEqual(OOLONG['text'] in data['answer'], supported)
                self.assertEqual(len(model.calls), 2)

    def test_unconfirmed_coverage_keeps_verified_claim_and_displays_limitation(self):
        note = '本次无法确认资料是否覆盖所问的全部内容，以下仅说明可核实的部分。'
        red_claim = claim(RED, 'e1', '红茶的工艺包含揉捻和干燥。')
        model = ScriptedModel([red_claim], lambda row, targets: {
            'supported': True, 'covered_targets': [targets['红茶']]})
        response = self.run_question(model, [RED], [note])
        self.assertIn(red_claim['text'], make_answer_block(response)['text'])
        self.assertIn(note, make_answer_block(response)['text'])
        self.assertEqual(response['data']['grounding']['status'], 'partial')
        # Keep the upstream retrieval-level uncertainty note and the new
        # object-specific unresolved target; neither claims evidence is absent.
        uncertainty = '本次未能核实乌龙茶的加工。'
        self.assertEqual(response['unmet_requirements'], [note, uncertainty])
        self.assertEqual(response['data']['evidence_limitations'], [note, uncertainty])
        self.assertNotIn('资料不足', make_answer_block(response)['text'])
        self.assertEqual(len(model.calls), 2)

    def test_no_evidence_keeps_fixed_abstention_with_no_model_calls(self):
        model = ScriptedModel([], lambda row, targets: {})
        response = self.run_question(model, [], [GAP])
        self.assertEqual(response['status'], 'no_match')
        self.assertEqual(response['data']['answer'], INSUFFICIENT)
        self.assertCountEqual(response['unmet_requirements'], [RED_LIMITATION, LIMITATION])
        self.assertFalse(needs_model_review([response]))
        self.assertFalse(model.calls)
