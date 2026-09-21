"""Agent tool contracts with fake storage and model decisions, no paid calls."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import ValidationError

from app.models.chat_models import ChatRequest
from app.models.documentary_models import DocumentaryAction
from app.tools.documentary_tools import DocumentaryTools
from app.tools.evidence_check_tool import EvidenceCheckTool
import test_documentary_agent as research
import test_documentary_team as team


class AgentToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_planner_uses_scoped_inventory_and_verifier_receives_checks(self):
        w = team.TeamTests().workflow([{'approved': True, 'feedback': 'OK'}])
        w.search_service.list_indexed_documents = AsyncMock(return_value=[
            {'file_name': 'policy.pdf', 'title': 'Policy', 'page_number': 1, 'owner_id': 'private-data'}])
        result = await w.run(ChatRequest(message='Question', mode='documents'), user_id='alice')
        w.search_service.list_indexed_documents.assert_awaited_once_with(limit=40, owner_id='alice')
        calls = w.llm_service.generate.call_args_list
        plan_data = json.loads(calls[0].kwargs['prompt'].split('\nDATA:\n')[1])
        self.assertIn('policy.pdf', plan_data['planning_tools']['document_inventory'])
        self.assertNotIn('private-data', str(plan_data))
        review_data = json.loads(calls[1].kwargs['prompt'].split('\nDATA:\n')[1])
        self.assertTrue(review_data['verification_tools']['structurally_valid'])
        self.assertEqual(result.evaluation['llm_calls'], 4)
        self.assertEqual(result.evaluation['documentary_team']['support_tool_calls'], 2)
        self.assertTrue(result.critic_passed)

    async def test_inventory_outage_is_optional_and_sanitized(self):
        w = team.TeamTests().workflow([{'approved': True, 'feedback': 'OK'}])
        w.search_service.list_indexed_documents = AsyncMock(side_effect=RuntimeError('secret database URI'))
        result = await w.run(ChatRequest(message='Question'))
        self.assertTrue(result.critic_passed)
        self.assertNotIn('secret database URI', result.model_dump_json())
        self.assertNotIn('secret database URI', w.llm_service.generate.call_args_list[0].kwargs['prompt'])

    async def test_comparison_rechecks_owner_and_rejects_unknown_ids_before_reads(self):
        docs = {'a': research.passage('a', 'Budget 100 euros.'), 'b': research.passage('b', 'Budget 200 euros.')}
        search = SimpleNamespace(get_passage=AsyncMock(side_effect=lambda key, owner_id: docs[key]))
        tools = DocumentaryTools(None, search)
        with self.assertRaises(ValueError):
            await tools.comparer_passages(['a', 'unknown'], 'alice', docs)
        search.get_passage.assert_not_awaited()
        expanded, report = await tools.comparer_passages(['a', 'b'], 'alice', docs)
        self.assertEqual([call.kwargs['owner_id'] for call in search.get_passage.call_args_list], ['alice', 'alice'])
        self.assertEqual(report['numbers_only_in_first'], ['100'])
        self.assertEqual(report['numbers_only_in_second'], ['200'])
        self.assertFalse(report['semantic_contradiction_evaluated'])
        self.assertEqual([doc.document_id for doc in expanded], ['a', 'b'])

    async def test_comparison_access_revocation_stops_answer(self):
        w = research.DocumentaryAgentTests().workflow([
            research.action('rechercher', query='budgets'),
            research.action('comparer_passages', passage_ids=['a', 'b']),
            research.action('answer', text='Must not run [1].')])
        docs = [research.passage('a', 'Budget 100.'), research.passage('b', 'Budget 200.')]
        w.documentary_agent.tools.rechercher.return_value = (docs, {})
        tools = DocumentaryTools(None, SimpleNamespace(get_passage=AsyncMock(return_value=None)))
        w.documentary_agent.tools.comparer_passages = tools.comparer_passages
        result = await w.run(ChatRequest(message='Compare les budgets', mode='documents'), user_id='alice')
        self.assertEqual(result.evaluation['answer']['reason'], 'passage_unavailable')
        self.assertEqual(w.llm_service.documentary_step.await_count, 2)
        self.assertNotIn('Must not run', result.answer)

    async def test_researcher_selects_comparison_and_receives_results_within_budget(self):
        w = research.DocumentaryAgentTests().workflow([
            research.action('rechercher', query='budgets'),
            research.action('comparer_passages', passage_ids=['a', 'b']),
            research.action('answer', text='100 dans le premier [1], 200 dans le second [2].')])
        docs = [research.passage('a', 'Budget 100.'), research.passage('b', 'Budget 200.')]
        w.documentary_agent.tools.rechercher.return_value = (docs, {})
        tools = DocumentaryTools(None, SimpleNamespace(get_passage=AsyncMock(side_effect=docs)))
        w.documentary_agent.tools.comparer_passages = tools.comparer_passages
        result = await w.run(ChatRequest(message='Compare les budgets', mode='documents'), user_id='alice')
        self.assertTrue(result.critic_passed)
        self.assertEqual(result.evaluation['documentary_agent']['llm_calls'], 3)
        self.assertEqual(result.evaluation['documentary_agent']['tool_calls'], 2)
        self.assertEqual(result.evaluation['documentary_agent']['searches'], 1)
        observations = w.llm_service.documentary_step.call_args.kwargs['observations']
        self.assertEqual(observations[-1]['comparison']['numbers_only_in_second'], ['200'])

    async def test_web_comparison_uses_snapshots_without_fetch(self):
        docs = {key: research.passage(key) for key in ['web:a', 'web:b']}
        tools = DocumentaryTools(None, SimpleNamespace(get_passage=AsyncMock()))
        await tools.comparer_passages(list(docs), 'alice', docs)
        tools.search_service.get_passage.assert_not_awaited()

    def test_comparison_schema_rejects_duplicates_and_extra_arguments(self):
        for fields in ({'passage_ids': ['a', 'a']}, {'passage_ids': ['a']},
                       {'passage_ids': ['a', 'b'], 'owner_id': 'victim'},
                       {'passage_ids': ['a', 'b'], 'query': 'unexpected'}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                DocumentaryAction(action='comparer_passages', **fields)

    def test_verifier_checks_numbers_only_against_cited_excerpts(self):
        documents = [research.passage('a', 'Budget 100 euros.'), research.passage('b', 'Budget 200 euros.')]
        check = EvidenceCheckTool().run('Budget 200 euros [1].\n\nSources:\n[2] 999 euros', documents)
        self.assertTrue(check.success)  # Successful execution, not factual approval.
        self.assertEqual(check.metadata['claims'][0]['numbers_not_found'], ['200'])
        self.assertEqual(len(check.metadata['claims']), 1)
        self.assertFalse(check.metadata['factuality_evaluated'])
        invalid = EvidenceCheckTool().run('Budget 200 [99].', documents)
        self.assertFalse(invalid.metadata['structurally_valid'])
        self.assertEqual(invalid.metadata['invalid_labels'], [99])
