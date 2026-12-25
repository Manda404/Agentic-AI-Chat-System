"""Agent tool contracts with fake storage and model decisions, no paid calls."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from app.agents.hybrid_retriever_agent import HybridRetrieverAgent
from app.agents.reranker_agent import RerankerAgent
from app.config.settings import settings
from app.models.research_models import ResearchDecision
from app.services.search_service import SearchService
from app.tools.documentary_tools import DocumentaryTools
from app.tools.evidence_check_tool import EvidenceCheckTool
from app.workflows.chat_workflow import ChatWorkflow
from test_langgraph_workflow import FakeMemoryService, FakeSearchService, passage


class AgentToolTests(unittest.IsolatedAsyncioTestCase):
    async def test_comparison_rechecks_owner_and_rejects_unknown_ids_before_reads(self):
        docs = {'a': passage('a', 'Budget 100 euros.'), 'b': passage('b', 'Budget 200 euros.')}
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

    async def test_web_comparison_uses_snapshots_without_fetch(self):
        docs = {key: passage(key) for key in ['web:a', 'web:b']}
        tools = DocumentaryTools(None, SimpleNamespace(get_passage=AsyncMock()))
        await tools.comparer_passages(list(docs), 'alice', docs)
        tools.search_service.get_passage.assert_not_awaited()

    def test_comparison_schema_rejects_duplicates_and_extra_arguments(self):
        for fields in ({'passage_ids': ['a', 'a']}, {'passage_ids': ['a']},
                       {'passage_ids': ['a', 'b'], 'owner_id': 'victim'},
                       {'passage_ids': ['a', 'b'], 'query': 'unexpected'}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                ResearchDecision(action='compare', **fields)

    def test_verifier_checks_numbers_only_against_cited_excerpts(self):
        documents = [passage('a', 'Budget 100 euros.'), passage('b', 'Budget 200 euros.')]
        check = EvidenceCheckTool().run('Budget 200 euros [1].\n\nSources:\n[2] 999 euros', documents)
        self.assertTrue(check.success)  # Successful execution, not factual approval.
        self.assertEqual(check.metadata['claims'][0]['numbers_not_found'], ['200'])
        self.assertEqual(len(check.metadata['claims']), 1)
        self.assertFalse(check.metadata['factuality_evaluated'])
        invalid = EvidenceCheckTool().run('Budget 200 [99].', documents)
        self.assertFalse(invalid.metadata['structurally_valid'])
        self.assertEqual(invalid.metadata['invalid_labels'], [99])

    async def test_read_unknown_id_never_queries_database(self):
        search = SimpleNamespace(get_passage=AsyncMock())
        with self.assertRaises(ValueError):
            await DocumentaryTools(None, search).lire_passage('guessed', 'alice', {'known'})
        search.get_passage.assert_not_awaited()

    async def test_read_unavailable_has_no_content(self):
        search = SimpleNamespace(get_passage=AsyncMock(return_value=None))
        with self.assertRaises(PermissionError):
            await DocumentaryTools(None, search).lire_passage('known', 'alice', {'known'})
        search.get_passage.assert_awaited_once_with('known', owner_id='alice')

    async def test_mongo_read_combines_identity_and_access_filter(self):
        search = SearchService.__new__(SearchService)
        search._collection = Mock()
        search._collection.find_one.return_value = None
        with patch.object(settings, 'document_scope_mode', 'owner'):
            self.assertIsNone(await search.get_passage('known', owner_id='alice'))
        query = search._collection.find_one.call_args.args[0]
        self.assertEqual(query['$and'][1], {'$or': [{'owner_id': 'alice'}, {'visibility': 'shared'}]})
        self.assertEqual(query['$and'][0]['$or'][0], {'document_id': 'known'})
        self.assertEqual(search._collection.find_one.call_args.args[1], {'embedding': 0})

    async def test_real_tools_use_the_pipeline_and_expand_the_stored_passage(self):
        search = FakeSearchService()
        search.results = [passage(text='Short summary. ' + 'More context. ' * 100)]
        search.get_passage = AsyncMock(return_value=search.results[0])
        workflow = ChatWorkflow(memory_service=FakeMemoryService(), search_service=search, llm_service=SimpleNamespace(), embedding_service=SimpleNamespace())
        workflow.retrieval.hybrid = HybridRetrieverAgent()
        workflow.retrieval.reranker = RerankerAgent()
        tools = DocumentaryTools(workflow.retrieval, search)
        documents, metrics = await tools.rechercher('context', 'alice', 'thread')
        self.assertEqual(search.search_calls, [('context', 'alice')])
        self.assertLessEqual(len(documents[0].snippet), 500)
        expanded = await tools.lire_passage('p1', 'alice', {'p1'})
        self.assertGreater(len(expanded.snippet), len(documents[0].snippet))
