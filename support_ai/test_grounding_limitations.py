"""Final question coverage, rather than retrieval heuristics, owns limitations."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from langchain_core.runnables import RunnableLambda

from .configuration import AgentConfig
from .grounding import (COVERAGE_PENDING, GroundingCoverageReview,
                        KnowledgeDraft, generate_grounded_answer)
from .planning import TaskStep
from .retrieval import KnowledgeRetriever
from .retry_decision import answer_targets
from .tool_services import create_tool_handlers


QUESTION = '先别推荐，介绍一下乌龙茶和绿茶的制作差别。'
GREEN = {'source_title': '茶类制造标准', 'text':
    'Green tea is made by quickly applying heat to fresh leaves to inactivate enzymes, followed by rolling and drying.'}
OOLONG = {'source_title': '茶类制造标准', 'text':
    'Oolong tea is a partially oxidized tea type. ISO 20715 describes steps including withering, tumbling, '
    'partial aeration/oxidation, enzyme inactivation, rolling or shaping, and drying.'}
BACKGROUND = {'source_title': '茶树品种研究', 'text':
    'Processing one cultivar by different methods produces differentiated chemical profiles.'}
GREEN_CLAIM = '绿茶制作通过快速加热鲜叶使酶失活，之后揉捻和干燥。'
OOLONG_CLAIM = '乌龙茶制作包括萎凋、摇青、部分氧化、酶失活、揉捻和干燥。'
BACKGROUND_CLAIM = '同一茶树品种使用不同加工方法可形成不同化学成分特征。'


def claim(text, source, source_id):
    return {'text': text, 'citations': [{'source_id': source_id, 'quote': source['text']}]}


class CoverageModel:
    def __init__(self, *, oolong=True, accepted=True, finding='supported', extra=False):
        self.oolong, self.accepted, self.finding, self.extra = oolong, accepted, finding, extra
        self.calls = []

    def with_structured_output(self, schema):
        def invoke(prompt):
            payload = json.loads(prompt.to_messages()[-1].content)
            self.calls.append((schema, payload))
            if schema is KnowledgeDraft:
                rows = [claim(GREEN_CLAIM, GREEN, 'e1')]
                if self.oolong:
                    rows.append(claim(OOLONG_CLAIM, OOLONG, 'e2'))
                if self.extra:
                    rows.extend([claim(BACKGROUND_CLAIM, BACKGROUND, 'e3'),
                                 claim('所有茶叶都必须采用完全相同的制作工序。', GREEN, 'e99')])
                return {'claims': rows}
            if schema is not GroundingCoverageReview:
                raise AssertionError('Comparison must use independent target coverage')
            targets = {target['subject']: target['id'] for target in payload['coverage_targets']}
            verdicts = []
            for row in payload['claims']:
                subject = '绿茶' if row['text'] == GREEN_CLAIM else '乌龙茶'
                verdicts.append(dict(claim_id=row['claim_id'], supported=(self.accepted or subject == '绿茶'),
                    standalone=True, relevant=True, covered_targets=[targets[subject]]))
            findings = []
            if payload['scan_targets']:
                for subject, key in targets.items():
                    status = 'supported' if subject == '绿茶' else self.finding
                    source, source_id = (GREEN, 'e1') if subject == '绿茶' else (OOLONG, 'e2')
                    quotes = [{'source_id': source_id, 'quote': source['text']}] if status == 'supported' else []
                    findings.append(dict(id=key, status=status, citations=quotes))
            return dict(verdicts=verdicts, target_evidence=findings)
        return RunnableLambda(invoke)


class FinalCoverageLimitationsTests(TestCase):
    def retriever(self, question=QUESTION, missing=('oolong_tea',)):
        retriever = KnowledgeRetriever(None, AgentConfig('fixture', 'disabled', False, False, '', 1))
        retriever.audit.append({'original_query': question, 'missing_subjects': list(missing),
                                'remaining_issues': ['subject_topic_gap']})
        return retriever

    def run_tool(self, model, sources, question=QUESTION):
        retriever = self.retriever(question)
        access = SimpleNamespace(search=Mock(return_value=sources), scoped_search=Mock(), notes=retriever.notes)
        handlers = create_tool_handlers(model, None, question, question, [], None, data_access=access)
        step = TaskStep(id='s1', intent='question_answering', tool='introduce_tea', request=question)
        result = handlers[step.tool](step, {}).model_dump()
        access.search.assert_called_once_with(question)
        return result

    def test_difference_word_keeps_both_requested_processing_targets(self):
        self.assertCountEqual(answer_targets(QUESTION),
            [('green_tea', 'processing', ''), ('oolong_tea', 'processing', '')])

    def test_keyword_miss_is_pending_not_a_public_claim_of_missing_direct_evidence(self):
        notes = self.retriever().notes()
        self.assertEqual(notes, [f'{COVERAGE_PENDING}:oolong_tea:processing'])
        self.assertFalse(any('未找到' in note or '资料不足' in note for note in notes))

    def test_complete_cited_answer_clears_rule_gap_and_filters_unasked_background(self):
        model = CoverageModel(extra=True)
        result = self.run_tool(model, [GREEN, OOLONG, BACKGROUND])
        data = result['data']
        self.assertEqual([row['text'] for row in data['grounding']['claims']], [GREEN_CLAIM, OOLONG_CLAIM])
        self.assertEqual(data['grounding']['rejected_count'], 2)
        self.assertEqual(data['grounding']['status'], 'partial')  # Rejected drafts remain auditable.
        self.assertEqual(result['unmet_requirements'], [])
        self.assertEqual(data['evidence_limitations'], [])
        self.assertNotIn('其余部分', data['answer'])
        self.assertNotIn('资料不足', data['answer'])
        self.assertNotIn('化学成分', data['answer'])
        self.assertEqual([schema for schema, _ in model.calls], [KnowledgeDraft, GroundingCoverageReview])

    def test_real_missing_subject_retains_a_specific_limitation(self):
        result = self.run_tool(CoverageModel(oolong=False, finding='not_found'), [GREEN])
        self.assertEqual(result['unmet_requirements'], ['关于乌龙茶的加工，本次资料不足以核实。'])
        self.assertIn(result['unmet_requirements'][0], result['data']['answer'])
        self.assertEqual(result['data']['grounding']['status'], 'partial')

    def test_uncertain_support_does_not_claim_evidence_was_absent(self):
        result = self.run_tool(CoverageModel(accepted=False, finding='uncertain'), [GREEN, OOLONG])
        self.assertEqual(result['unmet_requirements'], ['本次未能核实乌龙茶的加工。'])
        self.assertNotIn('资料不足', result['data']['answer'])
        self.assertNotIn(OOLONG_CLAIM, result['data']['answer'])

    def test_negated_facet_is_not_created_as_a_pending_answer_target(self):
        question = '比较绿茶和乌龙茶，不涉及加工工艺。'
        self.assertEqual(answer_targets(question), [])
        self.assertFalse(any(note.startswith(COVERAGE_PENDING) for note in self.retriever(question).notes()))

    def test_independent_subject_facets_are_not_cross_producted(self):
        question = '绿茶怎么冲泡，红茶怎么制作？'
        notes = self.retriever(question, missing=('green_tea', 'black_tea')).notes()
        self.assertCountEqual(notes, [f'{COVERAGE_PENDING}:green_tea:brewing',
                                     f'{COVERAGE_PENDING}:black_tea:processing'])

    def test_rejected_extra_draft_does_not_invent_an_unspecified_question_gap(self):
        from .test_grounding import ScriptedModel
        valid = claim(GREEN_CLAIM, GREEN, 'e1')
        invalid = claim('所有茶叶都必须采用完全相同的制作工序。', GREEN, 'e99')
        data, _ = generate_grounded_answer(ScriptedModel(drafts=[[valid, invalid]]), '介绍绿茶', [GREEN])
        self.assertEqual(data['grounding']['status'], 'partial')
        self.assertEqual(data['grounding']['rejected_count'], 1)
        self.assertIn(GREEN_CLAIM, data['answer'])
        self.assertNotIn('其余部分', data['answer'])
