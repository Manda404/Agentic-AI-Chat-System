import asyncio
import unittest

from app.services.evidence_preparation import EvidencePreparation
from app.state import GraphState
from app.models.chat_models import ChatRequest
import test_documentary_agent as helpers
import test_langgraph_workflow as baseline_helpers


class EvidencePreparationTests(unittest.IsolatedAsyncioTestCase):
    def state(self):
        return GraphState(conversation_id='test', user_message='Quel salaire ? Quels horaires ?', route='rag')

    def test_audit_removes_only_empty_and_identical_excerpts(self):
        state = self.state()
        docs = [helpers.passage('a', 'Deux jours.'), helpers.passage('b', '  Deux   jours. '),
                helpers.passage('c', 'Trois jours.'), helpers.passage('d', '  ')]
        kept = EvidencePreparation().run(state, docs)
        self.assertEqual([item.document_id for item in kept], ['a', 'c'])
        self.assertEqual(state.evaluation['evidence_audit']['excluded'], [
            {'document_id': 'b', 'reason': 'duplicate_excerpt', 'same_excerpt_as': 'a'},
            {'document_id': 'd', 'reason': 'empty_excerpt'}])
        self.assertEqual(len(docs), 4)

    def test_missing_origin_is_a_warning_not_a_claim_that_source_is_false(self):
        state = self.state()
        doc = helpers.passage('web:a').model_copy(update={'source': 'file:///private'})
        kept = EvidencePreparation().run(state, [doc])
        self.assertEqual(kept, [doc])
        self.assertEqual(state.evaluation['evidence_audit']['warnings'][0]['reason'], 'web_origin_unverified')
        self.assertFalse(state.evaluation['evidence_audit']['factuality_evaluated'])

    async def test_preparation_is_internal_without_extra_generation_in_agent_mode(self):
        w = helpers.DocumentaryAgentTests().workflow([helpers.action('rechercher', query='jours'),
                                                     helpers.action('answer', text='Deux jours [1].')])
        result = await w.run(ChatRequest(message='Jours ?', mode='documents'))
        self.assertEqual(w.llm_service.documentary_step.await_count, 2)
        self.assertFalse({'evidence_audit_agent', 'answer_coverage_agent'} & set(result.agents_used))
        self.assertIn('evidence_audit', result.evaluation)
        self.assertEqual(result.evaluation['evidence_audit']['llm_calls'], 0)
        self.assertNotIn('answer_coverage', result.evaluation)

    async def test_preparation_is_internal_without_extra_generation_in_baseline(self):
        w = baseline_helpers.LangGraphWorkflowTests().build_workflow()
        result = await w.run(ChatRequest(message='LangGraph ?', mode='documents'))
        self.assertTrue(result.critic_passed)
        self.assertFalse({'evidence_audit_agent', 'answer_coverage_agent'} & set(result.agents_used))
        self.assertIn('evidence_audit', result.evaluation)
        self.assertEqual(w.llm_service.grounded_answer.await_count, 1)

    async def test_parallel_preparation_does_not_share_state(self):
        auditor = EvidencePreparation()
        async def request(name):
            state = GraphState(conversation_id=name, user_message=name, draft_answer=name + ' [1].')
            state.search_results = auditor.run(state, [helpers.passage(name, name)])
            await asyncio.sleep(0)
            return state
        alice, bob = await asyncio.gather(request('Alice'), request('Bob'))
        self.assertNotIn('Bob', str(alice.evaluation))
        self.assertNotIn('Alice', str(bob.evaluation))
