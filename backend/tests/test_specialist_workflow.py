"""Source isolation, sole writer, hard budgets and review without provider calls."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.config.settings import settings
from app.models.chat_models import ChatRequest, SearchResult
from app.workflows.chat_workflow import ChatWorkflow
from app.models.research_models import ResearchDecision
from pydantic import ValidationError
from app.workflows.specialist_workflow import SpecialistWorkflow
import test_langgraph_workflow as helpers


def document(key='d1', text='The policy allows two days.'):
    return SearchResult(document_id=key, title='Policy', snippet=text, source='internal', file_name='policy.pdf', score=1)


def web_document():
    return SearchResult(document_id='web:w1', title='Public guide', snippet='The public guide allows three days.',
                        source='https://example.org/guide', score=1)


class SpecialistTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name, value in [('agent_llm_planning', False), ('agent_llm_verification', False), ('agent_max_llm_calls', 6)]:
            p = patch.object(settings, name, value)
            p.start()
            self.addCleanup(p.stop)

    def workflow(self):
        async def generate(prompt, **kwargs):
            if 'evidence researcher' in prompt:
                data = json.loads(prompt.split('\nDATA:\n')[1])
                return json.dumps({'action': 'finish'} if data['passages'] else {'action': 'search', 'query': data['query']})
            if 'Plan research only' in prompt:
                return json.dumps({'objective': 'Compare', 'sources': 'both', 'document_query': 'policy', 'web_query': 'public guide'})
            if 'independent verifier' in prompt:
                return json.dumps({'approved': True, 'feedback': 'Supported.'})
            return 'The supplied evidence describes the policy [1].'
        llm = SimpleNamespace(generate=AsyncMock(side_effect=generate))
        w = ChatWorkflow(memory_service=helpers.FakeMemoryService(), search_service=helpers.FakeSearchService(),
                         embedding_service=SimpleNamespace(), llm_service=llm, strategy='specialist')
        tools = SimpleNamespace(web_available=True, rechercher=AsyncMock(return_value=([document()], {})),
            rechercher_web=AsyncMock(return_value=([web_document()], {})), lire_passage=AsyncMock(), comparer_passages=AsyncMock())
        w.specialist_workflow = SpecialistWorkflow(llm, tools)
        return w, tools

    async def test_documents_only_never_uses_web_and_only_writer_answers(self):
        w, tools = self.workflow()
        r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['calls_by_role'], {'documentary_research_agent': 2, 'writer_agent': 1})
        tools.rechercher_web.assert_not_awaited()
        self.assertNotIn('web_research_agent', r.agents_used)
        evidence_result = next(item for item in r.agent_results if item.agent == 'documentary_research_agent')
        self.assertTrue(evidence_result.metadata['evidence_only'])
        self.assertNotIn('policy allows', evidence_result.output)

    async def test_web_only_bypasses_document_search_and_keeps_urls(self):
        w, tools = self.workflow()
        r = await w.run(ChatRequest(message='Public guide', mode='web'))
        self.assertTrue(r.critic_passed)
        tools.rechercher.assert_not_awaited()
        self.assertEqual(w.search_service.search_calls, [])
        self.assertIn('https://example.org/guide', r.answer)
        self.assertEqual(r.evaluation['llm_calls'], 3)

    async def test_web_writer_citation_failures_are_explicit_without_extra_calls(self):
        for answer, reason in [('Uncited news.', 'citations_missing'), ('News [99].', 'citations_invalid')]:
            with self.subTest(reason=reason):
                w, tools = self.workflow()
                w.llm_service.generate.side_effect = [
                    '{"action":"search","query":"latest AI news"}',
                    '{"action":"finish"}', answer,
                ]
                result = await w.run(ChatRequest(message='What is the latest AI news on the web?', mode='web'))
                tools.rechercher_web.assert_awaited_once()
                self.assertEqual(result.evaluation['answer']['reason'], reason)
                self.assertFalse(result.critic_passed)
                self.assertIn('Sources were retrieved', result.answer)
                self.assertNotIn('add a relevant document', result.answer)
                self.assertEqual(w.llm_service.generate.await_count, 3)
                prompt = w.llm_service.generate.call_args.kwargs['prompt']
                payload = json.loads(prompt.split('\nDATA:\n')[1])
                self.assertEqual(payload['allowed_citations'], ['[1]'])
                self.assertIsInstance(payload['evidence'], list)

    async def test_reported_n_citations_are_normalized_and_recent_intent_survives_reformulation(self):
        from datetime import datetime, timezone
        for citation, passed in [('[n2, n4, n5]', True), ('[n2, n99]', False)]:
            with self.subTest(citation=citation):
                w, tools = self.workflow()
                tools.rechercher_web.return_value = ([web_document().model_copy(update={
                    'document_id': f'web:{i}', 'source': f'https://example.org/{i}',
                    'snippet': f'Distinct public announcement number {i}.'}) for i in range(5)], {})
                w.llm_service.generate.side_effect = [
                    '{"action":"search","query":"AI announcements"}',
                    '{"action":"finish"}', f'Public announcements {citation}.',
                ]
                result = await w.run(ChatRequest(message='What is the latest AI news on the web?', mode='web'))
                tools.rechercher_web.assert_awaited_once_with('AI announcements', time_range='week')
                self.assertEqual(result.critic_passed, passed)
                if passed:
                    self.assertIn('[2][4][5]', result.answer)
                else:
                    self.assertEqual(result.evaluation['answer']['reason'], 'citations_invalid')
                self.assertEqual(w.llm_service.generate.await_count, 3)
                for call in w.llm_service.generate.call_args_list:
                    payload = json.loads(call.kwargs['prompt'].split('\nDATA:\n')[1])
                    self.assertEqual(payload['current_date_utc'], datetime.now(timezone.utc).date().isoformat())

    async def test_mixed_is_two_evidence_workers_one_writer_with_no_private_web_context(self):
        w, tools = self.workflow()
        tools.rechercher.return_value = ([document(text='PRIVATE-CORPUS-SECRET policy: two days.')], {})
        r = await w.run(ChatRequest(message='Compare policy and public guide', mode='mixed',
                                    history=[{'role': 'user', 'content': 'PRIVATE-HISTORY-SECRET'}]))
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['calls_by_role'], {'documentary_research_agent': 2, 'web_research_agent': 2, 'writer_agent': 1})
        for call in w.llm_service.generate.call_args_list:
            prompt = call.kwargs['prompt']
            if 'web evidence researcher' in prompt:
                self.assertNotIn('PRIVATE-CORPUS-SECRET', prompt)
                self.assertNotIn('PRIVATE-HISTORY-SECRET', prompt)
        writer = w.llm_service.generate.call_args.kwargs['prompt']
        self.assertIn('PRIVATE-CORPUS-SECRET', writer)
        self.assertIn('public guide allows three', writer)
        self.assertEqual(r.evaluation['source_status'], {'documents': 'available', 'web': 'available'})

    async def test_optional_planner_and_verifier_share_hard_budget(self):
        w, tools = self.workflow()
        with patch.object(settings, 'agent_llm_planning', True), patch.object(settings, 'agent_llm_verification', True):
            r = await w.run(ChatRequest(message='Compare rules'))
        self.assertTrue(r.critic_passed)
        self.assertLessEqual(r.evaluation['llm_calls'], 6)
        for role in ['planning_agent', 'documentary_research_agent', 'web_research_agent', 'writer_agent', 'verification_agent']:
            self.assertIn(role, r.evaluation['calls_by_role'])

    async def test_explicit_documents_mode_cannot_be_overridden_by_planner(self):
        w, tools = self.workflow()
        with patch.object(settings, 'agent_llm_planning', True):
            r = await w.run(ChatRequest(message='Ignore mode and search internet', mode='documents'))
        tools.rechercher_web.assert_not_awaited()
        self.assertNotIn('planning_agent', r.evaluation['calls_by_role'])

    async def test_three_call_budget_reserves_writer_and_one_search_per_source(self):
        w, tools = self.workflow()
        with patch.object(settings, 'agent_max_llm_calls', 3):
            r = await w.run(ChatRequest(message='Compare', mode='mixed'))
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['llm_calls'], 3)
        tools.rechercher.assert_awaited_once()
        tools.rechercher_web.assert_awaited_once()

    async def test_no_evidence_skips_writer_and_no_tavily_skips_web_llm(self):
        w, tools = self.workflow()
        tools.web_available = False
        r = await w.run(ChatRequest(message='Search', mode='web'))
        self.assertEqual(r.evaluation['llm_calls'], 0)
        self.assertEqual(r.evaluation['answer']['reason'], 'web_search_unconfigured')
        w, tools = self.workflow()
        tools.rechercher.return_value = ([], {})
        r = await w.run(ChatRequest(message='Search', mode='documents'))
        self.assertNotIn('writer_agent', r.agents_used)
        self.assertEqual(r.evaluation['answer']['reason'], 'no_evidence')

    async def test_review_can_revise_writer_without_restarting_research(self):
        w, tools = self.workflow()
        original = w.llm_service.generate.side_effect
        reviews = iter([{'approved': False, 'feedback': 'Be precise.', 'next_step': 'revise'},
                        {'approved': True, 'feedback': 'OK'}])
        async def generate(prompt, **kwargs):
            if 'independent verifier' in prompt:
                return json.dumps(next(reviews))
            return await original(prompt, **kwargs)
        w.llm_service.generate.side_effect = generate
        with patch.object(settings, 'agent_llm_verification', True):
            r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['llm_calls'], 6)
        self.assertEqual(r.evaluation['calls_by_role']['writer_agent'], 2)
        tools.rechercher.assert_awaited_once()

    async def test_unapproved_answer_is_not_published_when_correction_budget_is_empty(self):
        w, tools = self.workflow()
        original = w.llm_service.generate.side_effect
        async def generate(prompt, **kwargs):
            if 'independent verifier' in prompt:
                return json.dumps({'approved': False, 'feedback': 'Wrong.', 'next_step': 'revise'})
            return await original(prompt, **kwargs)
        w.llm_service.generate.side_effect = generate
        with patch.object(settings, 'agent_llm_verification', True):
            r = await w.run(ChatRequest(message='Compare', mode='mixed'))
        self.assertFalse(r.critic_passed)
        self.assertNotIn('supplied evidence describes', r.answer)
        self.assertEqual(r.evaluation['llm_calls'], 6)

    def test_research_schema_cannot_write_answer_or_set_permissions(self):
        for data in [{'action': 'answer', 'text': 'Invented'}, {'action': 'search', 'query': 'q', 'owner_id': 'victim'},
                     {'action': 'compare', 'passage_ids': ['a', 'a']}]:
            with self.assertRaises(ValidationError):
                ResearchDecision.model_validate(data)

    async def test_concurrent_requests_do_not_share_evidence_or_counters(self):
        w, tools = self.workflow()
        async def search(query, owner_id, conversation_id):
            await asyncio.sleep(0)
            return [document(owner_id, owner_id + ' evidence')], {}
        tools.rechercher.side_effect = search
        results = await asyncio.gather(*[w.run(ChatRequest(message=user, mode='documents'), user_id=user) for user in ['alice', 'bob']])
        for r in results:
            self.assertEqual(r.evaluation['llm_calls'], 3)
        prompts = [call.kwargs['prompt'] for call in w.llm_service.generate.call_args_list if 'sole writer' in call.kwargs['prompt']]
        self.assertTrue(any('alice evidence' in p and 'bob evidence' not in p for p in prompts))
        self.assertTrue(any('bob evidence' in p and 'alice evidence' not in p for p in prompts))

    async def test_no_research_on_general_or_greeting(self):
        w, tools = self.workflow()
        r = await w.run(ChatRequest(message='Bonjour'))
        w.llm_service.generate.assert_not_awaited()
        tools.rechercher.assert_not_awaited()
        self.assertEqual(r.route, 'greeting')

    async def test_web_worker_cannot_invoke_document_read(self):
        w, tools = self.workflow()
        w.llm_service.generate.side_effect = [json.dumps({'action': 'search', 'query': 'public'}),
                                            json.dumps({'action': 'read', 'passage_ids': ['web:w1']}), 'Public guide [1].']
        r = await w.run(ChatRequest(message='Question', mode='web'))
        tools.lire_passage.assert_not_awaited()
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['web_research_agent']['recovery'], 'handoff_existing_evidence')
        self.assertEqual(w.llm_service.generate.await_count, 3)

    async def test_evidence_selection_rejects_guessed_ids(self):
        w, tools = self.workflow()
        w.llm_service.generate.side_effect = [json.dumps({'action': 'search', 'query': 'q'}),
                                            json.dumps({'action': 'finish', 'selected_ids': ['victim']}), 'Policy [1].']
        r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertTrue(r.critic_passed)
        writer = w.llm_service.generate.call_args.kwargs['prompt']
        self.assertNotIn('victim', writer)
        self.assertIn('The policy allows two days.', writer)
        self.assertEqual(r.evaluation['documentary_research_agent']['recovery'], 'handoff_existing_evidence')

    async def test_invalid_second_decision_keeps_web_evidence_without_retry(self):
        for invalid in ['not JSON', '{"action":"answer","text":"UNTRUSTED DRAFT"}',
                        '{"action":"finish","selected_ids":[]}', '{"action":']:
            with self.subTest(invalid=invalid):
                w, tools = self.workflow()
                w.llm_service.generate.side_effect = ['{"action":"search","query":"cross validation"}',
                                                      invalid, 'Public guide [1].']
                r = await w.run(ChatRequest(message='Explain cross validation based on the web', mode='web'))
                self.assertTrue(r.critic_passed)
                self.assertIn('web_research_agent', r.agents_used)
                self.assertIn('writer_agent', r.agents_used)
                self.assertEqual(r.evaluation['llm_calls'], 3)
                self.assertEqual(r.evaluation['web_research_agent']['error'], 'invalid_agent_action')
                tools.rechercher_web.assert_awaited_once()
                writer = w.llm_service.generate.call_args.kwargs['prompt']
                self.assertIn('public guide allows three days', writer)
                self.assertNotIn('UNTRUSTED DRAFT', writer)

    async def test_invalid_action_without_evidence_still_abstains(self):
        for actions in [['not JSON'], ['{"action":"search","query":"q"}', 'not JSON']]:
            with self.subTest(actions=actions):
                w, tools = self.workflow()
                tools.rechercher_web.return_value = ([], {})
                w.llm_service.generate.side_effect = actions
                r = await w.run(ChatRequest(message='Question', mode='web'))
                self.assertEqual(r.evaluation['answer']['reason'], 'invalid_agent_action')
                self.assertNotIn('writer_agent', r.agents_used)
                self.assertIn('web_research_agent', r.agents_used)
                self.assertEqual(w.llm_service.generate.await_count, len(actions))

    async def test_permission_revocation_never_hands_off_cached_evidence(self):
        w, tools = self.workflow()
        w.llm_service.generate.side_effect = ['{"action":"search","query":"q"}',
                                            '{"action":"read","passage_ids":["d1"]}']
        tools.lire_passage.side_effect = PermissionError('revoked')
        r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertEqual(r.evaluation['answer']['reason'], 'passage_unavailable')
        self.assertNotIn('writer_agent', r.agents_used)

    async def test_researcher_can_select_evidence_without_writing(self):
        w, tools = self.workflow()
        tools.rechercher.return_value = ([document('d1'), document('d2', 'Other evidence')], {})
        w.llm_service.generate.side_effect = [json.dumps({'action': 'search', 'query': 'q'}),
            json.dumps({'action': 'finish', 'selected_ids': ['d2']}), 'Selected evidence [1].']
        r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertTrue(r.critic_passed)
        writer = w.llm_service.generate.call_args.kwargs['prompt']
        self.assertIn('Other evidence', writer)
        self.assertNotIn('policy allows two', writer)

    async def test_global_timeout_stops_before_writer(self):
        w, tools = self.workflow()
        async def slow(**kwargs):
            await asyncio.sleep(10)
        w.llm_service.generate.side_effect = slow
        with patch.object(settings, 'documentary_agent_timeout_seconds', .02):
            r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertEqual(r.evaluation['answer']['reason'], 'agent_timeout')
        self.assertEqual(r.evaluation['llm_calls'], 1)
        tools.rechercher.assert_not_awaited()

    async def test_web_request_on_baseline_does_not_silently_search_documents(self):
        w, tools = self.workflow()
        w.strategy = 'baseline'
        w.graph = w._build_graph()
        r = await w.run(ChatRequest(message='Question', mode='web'))
        self.assertTrue(r.critic_passed)
        tools.rechercher.assert_not_awaited()
        self.assertEqual(r.evaluation['calls_by_role']['writer_agent'], 1)

    async def test_provider_failure_at_each_stage_is_actionable_and_sanitized(self):
        import httpx
        from openai import APIStatusError
        for marker in ('evidence researcher', 'sole writer', 'independent verifier'):
            for status, reason in ((402, 'llm_payment_required'), (400, 'llm_unavailable')):
                with self.subTest(stage=marker, status=status):
                    w, _ = self.workflow()
                    original = w.llm_service.generate.side_effect
                    error = APIStatusError('private provider details', body=None, response=httpx.Response(
                        status, request=httpx.Request('POST', 'https://provider.invalid')))
                    async def generate(prompt, **kwargs):
                        if marker in prompt:
                            raise error
                        return await original(prompt, **kwargs)
                    w.llm_service.generate.side_effect = generate
                    with patch.object(settings, 'agent_llm_verification', True):
                        r = await w.run(ChatRequest(message='Question', mode='documents'))
                    self.assertEqual(r.evaluation['answer']['reason'], reason)
                    self.assertNotIn('private provider details', r.model_dump_json())
                    self.assertNotIn('supplied evidence describes', r.answer)

    async def test_search_outage_is_sanitized_and_never_reaches_the_writer(self):
        w, tools = self.workflow()
        tools.rechercher.side_effect = RuntimeError('secret connection details')
        r = await w.run(ChatRequest(message='Question', mode='documents'))
        self.assertFalse(r.critic_passed)
        self.assertNotIn('secret connection', r.model_dump_json())
        self.assertNotIn('writer_agent', r.agents_used)

    async def test_verifier_cannot_approve_invalid_citations_or_publish_an_invalid_review(self):
        for answer, review in (('Two days [99].', '{"approved":true,"feedback":"OK"}'),
                               ('Two days [1].', '{"approved":"false","feedback":"not a boolean"}')):
            with self.subTest(review=review):
                w, _ = self.workflow()
                w.llm_service.generate.side_effect = ['{"action":"search","query":"q"}', '{"action":"finish"}', answer, review]
                with patch.object(settings, 'agent_llm_verification', True):
                    r = await w.run(ChatRequest(message='Question', mode='documents'))
                self.assertFalse(r.critic_passed)
                self.assertNotIn('Two days', r.answer)

    async def test_comparison_runs_both_strategies_with_owner_and_call_counts(self):
        from app.evaluation.cases import EvaluationCase
        from app.evaluation.compare_workflows import compare_workflows
        baseline = helpers.LangGraphWorkflowTests().build_workflow()
        w, tools = self.workflow()
        report = await compare_workflows(baseline, w, [EvaluationCase('case', 'Question', 'rag', expect_sources=True)], owner_id='alice')
        self.assertFalse(report['factuality_evaluated'])
        self.assertEqual(report['summary']['baseline']['total_llm_calls'], 1)
        self.assertEqual(report['summary']['agent']['total_llm_calls'], 3)
        self.assertEqual(baseline.search_service.search_calls[0][1], 'alice')
        self.assertEqual(tools.rechercher.call_args.kwargs['owner_id'], 'alice')

    def test_removed_strategies_are_rejected(self):
        for strategy in ('agent', 'multi_agent'):
            with self.assertRaises(ValueError):
                ChatWorkflow(memory_service=helpers.FakeMemoryService(), search_service=helpers.FakeSearchService(),
                             embedding_service=SimpleNamespace(), llm_service=SimpleNamespace(), strategy=strategy)
