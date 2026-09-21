"""Cost controls tested with local counters and provider doubles only."""
import asyncio
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.config.settings import settings
from app.services.embedding_service import HuggingFaceEmbeddingService, request_embedding_cache
from app.services.llm_service import LLMService
from app.services.provider_budget import ProviderBudgetError, _reserve
from app.models.chat_models import ChatRequest
from app.workflows.chat_workflow import ChatWorkflow
import test_langgraph_workflow as workflow_helpers


class EconomyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / 'usage.sqlite3')
        for name, value in [('provider_budget_path', self.path), ('provider_daily_request_limit', 3),
                            ('llm_provider', 'huggingface')]:
            patcher = patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def llm(self):
        with patch.object(LLMService, '_initialize_client'):
            service = LLMService()
        service.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(
            return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='OK'))],
                                         usage=SimpleNamespace(prompt_tokens=12, completion_tokens=2, total_tokens=14))))))
        return service

    async def test_default_workflow_selects_baseline(self):
        with patch.object(settings, 'chat_strategy', 'baseline'):
            workflow = ChatWorkflow(memory_service=workflow_helpers.FakeMemoryService(), search_service=workflow_helpers.FakeSearchService(),
                                    llm_service=self.llm(), embedding_service=SimpleNamespace())
        self.assertEqual(workflow.strategy, 'baseline')
        self.assertNotIn('documentary', workflow.graph.get_graph().nodes)

    async def test_restart_and_concurrency_cannot_bypass_daily_limit(self):
        async def reserve():
            try:
                await asyncio.to_thread(_reserve, self.path, 3, '2026-09-21')
                return True
            except ProviderBudgetError:
                return False
        results = await asyncio.gather(*(reserve() for _ in range(12)))
        self.assertEqual(sum(results), 3)
        with self.assertRaises(ProviderBudgetError):
            _reserve(self.path, 3, '2026-09-21')
        _reserve(self.path, 3, '2026-09-22')

    async def test_remote_attempts_are_bounded_across_new_clients(self):
        llm = self.llm()
        llm.client.chat.completions.create.side_effect = TimeoutError()
        for _ in range(3):
            with self.assertRaises(TimeoutError):
                await llm.generate('test')
        restarted = self.llm()
        with self.assertRaises(ProviderBudgetError):
            await restarted.generate('test')
        restarted.client.chat.completions.create.assert_not_awaited()
        self.assertEqual(restarted.last_call_reason, 'provider_daily_limit')

    async def test_zero_budget_blocks_both_remote_generation_and_embeddings(self):
        llm = self.llm()
        embedder = HuggingFaceEmbeddingService()
        embedder.api_key = 'fake'
        client = AsyncMock()
        context = AsyncMock()
        context.__aenter__.return_value = client
        with patch.object(settings, 'provider_daily_request_limit', 0), patch('app.services.embedding_service.httpx.AsyncClient', return_value=context):
            with self.assertRaises(ProviderBudgetError):
                await llm.generate('test')
            with self.assertRaises(ProviderBudgetError):
                await embedder.embed_texts(['test'])
        llm.client.chat.completions.create.assert_not_awaited()
        client.post.assert_not_awaited()

    async def test_llm_and_embeddings_share_one_daily_budget(self):
        llm = self.llm()
        embedder = HuggingFaceEmbeddingService()
        embedder.api_key = 'fake'
        client = AsyncMock()
        client.post.return_value = SimpleNamespace(raise_for_status=lambda: None, json=lambda: [[1.0, 0.0]])
        context = AsyncMock()
        context.__aenter__.return_value = client
        with patch.object(settings, 'provider_daily_request_limit', 1), patch.object(settings, 'embedding_dimensions', 2), patch('app.services.embedding_service.httpx.AsyncClient', return_value=context):
            await embedder.embed_texts(['test'])
            with self.assertRaises(ProviderBudgetError):
                await llm.generate('test')
        client.post.assert_awaited_once()
        llm.client.chat.completions.create.assert_not_awaited()

    async def test_budget_storage_failure_blocks_remote_calls(self):
        llm = self.llm()
        with patch('app.services.provider_budget.sqlite3.connect', side_effect=sqlite3.OperationalError('unavailable')):
            with self.assertRaises(ProviderBudgetError):
                await llm.generate('test')
        llm.client.chat.completions.create.assert_not_awaited()
        self.assertEqual(llm.last_call_reason, 'provider_budget_unavailable')

    async def test_local_generation_is_exempt_and_output_is_capped(self):
        llm = self.llm()
        with patch.object(settings, 'provider_daily_request_limit', 0), patch.object(settings, 'llm_provider', 'ollama'), patch.object(settings, 'llm_max_output_tokens', 768):
            await llm.generate('test', max_tokens=2048)
        self.assertEqual(llm.client.chat.completions.create.call_args.kwargs['max_tokens'], 768)
        self.assertFalse(Path(self.path).exists())

    async def test_query_embedding_reused_across_child_task_and_reranker(self):
        embedder = HuggingFaceEmbeddingService()
        embedder.embed_texts = AsyncMock(return_value=[[1.0, 0.0]])
        with request_embedding_cache():
            first, = await asyncio.gather(embedder.embed_query('query'))
            first[0] = 999  # Consumers cannot mutate the cached vector.
            self.assertEqual(await embedder.embed_query('query'), [1.0, 0.0])
        embedder.embed_texts.assert_awaited_once()
        with request_embedding_cache():
            await embedder.embed_query('query')
        self.assertEqual(embedder.embed_texts.await_count, 2)

    async def test_failed_embedding_is_not_retried_by_reranker(self):
        embedder = HuggingFaceEmbeddingService()
        embedder.embed_texts = AsyncMock(side_effect=RuntimeError('provider unavailable'))
        with request_embedding_cache():
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    await embedder.embed_query('query')
        embedder.embed_texts.assert_awaited_once()

    async def test_full_retrieval_embeds_query_only_once(self):
        from unittest.mock import Mock
        from app.services.retrieval_pipeline import RetrievalPipeline
        from app.models.chat_models import SearchResult
        from app.state import GraphState
        embedder = HuggingFaceEmbeddingService()
        embedder.embed_texts = AsyncMock(return_value=[[1.0, 0.0]])
        document = dict(document_id='doc', title='Guide', snippet='Useful evidence.', source='test', score=1,
                        embedding=[1.0, 0.0])
        search = SimpleNamespace(collection=SimpleNamespace(aggregate=Mock(return_value=[document])),
                                 _search_access_filter=lambda owner: {}, index_name='test',
                                 search=AsyncMock(return_value=[SearchResult(**document)]))
        with patch.object(settings, 'semantic_reranker_enabled', True):
            retrieval = RetrievalPipeline(search, embedder)
        state = GraphState(conversation_id='test', user_message='question')
        await retrieval.run(state)
        self.assertTrue(state.retrieval_metrics['semantic_reranking_used'])
        self.assertEqual(state.retrieval_metrics['vector_count'], 1)
        embedder.embed_texts.assert_awaited_once_with(['question'])

    async def test_retrieval_cache_does_not_cross_concurrent_requests(self):
        embedder = HuggingFaceEmbeddingService()
        embedder.embed_texts = AsyncMock(return_value=[[1.0, 0.0]])
        async def request():
            with request_embedding_cache():
                await embedder.embed_query('same query')
                await asyncio.sleep(0)
                await embedder.embed_query('same query')
        await asyncio.gather(request(), request())
        self.assertEqual(embedder.embed_texts.await_count, 2)

    async def test_startup_does_not_probe_model(self):
        from app.main import lifespan
        service = SimpleNamespace(llm=SimpleNamespace(check_availability=AsyncMock()), close=AsyncMock())
        with patch('app.main.ApplicationServices', return_value=service):
            async with lifespan(SimpleNamespace(state=SimpleNamespace())):
                await asyncio.sleep(0)
        service.llm.check_availability.assert_not_awaited()
        service.close.assert_awaited_once()

    async def test_history_is_bounded_and_budget_failure_is_explicit(self):
        workflow = workflow_helpers.LangGraphWorkflowTests().build_workflow()
        request = ChatRequest(message='question', mode='general', history=[{'role': 'user', 'content': 'x' * 5000}])
        with patch.object(settings, 'max_history_chars', 2000):
            await workflow.run(request)
        self.assertEqual(len(workflow.llm_service.summarize.call_args.args[1]), 2000)
        workflow.llm_service.summarize.side_effect = ProviderBudgetError()
        result = await workflow.run(request)
        self.assertEqual(result.evaluation['answer']['reason'], 'provider_daily_limit')
        self.assertIn('protect your credits', result.answer)
        workflow.llm_service.grounded_answer.side_effect = ProviderBudgetError()
        result = await workflow.run(ChatRequest(message='question', mode='documents'))
        self.assertEqual(result.evaluation['answer']['reason'], 'provider_daily_limit')
