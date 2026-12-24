import unittest
from unittest.mock import AsyncMock, patch
import httpx

from app.config.settings import settings
from app.services.tavily_service import TavilyService
from app.services.news_intent import news_time_range


class TavilyTests(unittest.IsolatedAsyncioTestCase):
    def test_news_window_preserves_historical_and_general_questions(self):
        self.assertEqual(news_time_range('What is the latest AI news on the web?'), 'week')
        self.assertEqual(news_time_range("Les dernières actualités IA aujourd'hui"), 'day')
        self.assertEqual(news_time_range('Latest AI news this month'), 'month')
        self.assertIsNone(news_time_range('Latest AI news in 2024'))
        self.assertIsNone(news_time_range('Explain neural networks'))

    async def test_recent_news_filters_and_publication_date_reach_evidence(self):
        client = AsyncMock()
        client.post.return_value = httpx.Response(200, request=httpx.Request('POST', 'https://api.tavily.com/search'), json={'results': [
            {'url': 'https://example.org/news', 'content': 'An announcement.', 'published_date': '2026-09-21'}]})
        with patch.object(settings, 'tavily_api_key', 'test-key'), patch('app.services.tavily_service.httpx.AsyncClient') as factory:
            factory.return_value.__aenter__.return_value = client
            documents, metrics = await TavilyService().search('AI announcements', time_range='week')
        payload = client.post.call_args.kwargs['json']
        self.assertEqual(payload['topic'], 'news')
        self.assertEqual(payload['time_range'], 'week')
        self.assertEqual(payload['search_depth'], 'basic')
        self.assertIn('2026-09-21', documents[0].snippet)
        self.assertEqual(metrics['time_range'], 'week')
        client.post.assert_awaited_once()

    async def test_request_contract_and_safe_results(self):
        response = httpx.Response(200, request=httpx.Request('POST', 'https://api.tavily.com/search'), json={'results': [
            {'title': 'Official', 'url': 'https://example.org/news', 'content': 'Public evidence'},
            {'title': 'Bad', 'url': 'javascript:alert(1)', 'content': 'bad'},
            {'title': 'Duplicate', 'url': 'https://example.org/news', 'content': 'same'}]})
        client = AsyncMock()
        client.post.return_value = response
        with patch.object(settings, 'tavily_api_key', 'test-key'), patch('app.services.tavily_service.httpx.AsyncClient') as factory:
            factory.return_value.__aenter__.return_value = client
            documents, metrics = await TavilyService().search('public query')
        self.assertEqual(len(documents), 1)
        self.assertTrue(documents[0].document_id.startswith('web:'))
        self.assertEqual(documents[0].source, 'https://example.org/news')
        self.assertEqual(client.post.call_args.kwargs['json']['query'], 'public query')
        self.assertFalse(client.post.call_args.kwargs['json']['include_answer'])
        self.assertNotIn('history', client.post.call_args.kwargs['json'])
        self.assertNotIn('time_range', client.post.call_args.kwargs['json'])

    async def test_no_key_no_network(self):
        with patch.object(settings, 'tavily_api_key', ''), patch('app.services.tavily_service.httpx.AsyncClient') as client:
            with self.assertRaises(RuntimeError):
                await TavilyService().search('query')
            client.assert_not_called()
