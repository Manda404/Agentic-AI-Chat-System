"""Traces hold timings and outcomes only, never private text, and never break an answer."""
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config.settings import settings
from app.dependencies.auth_dependencies import get_current_user
from app.dependencies.services import get_application_services, get_auth_service
from app.models.auth_models import UserResponse
from app.models.chat_models import ChatRequest
from app.routers import observability_router
from app.services.llm_service import LLMService
from app.services.trace_store import TraceStore, build_timeline, percentile
from app.workflows.chat_workflow import ChatWorkflow
from app.workflows.team_workflow import TeamWorkflow
import test_langgraph_workflow as helpers
from test_autonomous_workflow import doc
from test_team_workflow import ALPHA, BETA, ROLES, plan, research, review, verdicts


class ObservabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (('provider_budget_path', str(Path(tmp.name) / 'usage.sqlite3')), ('llm_provider', 'huggingface'), ('provider_daily_request_limit', 50)):
            patcher = patch.object(settings, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = TraceStore()

    def workflow(self, fail=False):
        script = {'lead': plan(ALPHA, BETA), 'judge': verdicts('proven', 'proven'), 'evaluator': review([1, 2])}

        async def create(messages, **kwargs):
            if fail:
                raise RuntimeError('provider-secret')
            prompt = messages[0]['content']
            role = next(role for text, role in ROLES.items() if text in prompt)
            content = 'SECRETANSWER [1]. Beta [2].' if role == 'writer' else json.dumps(research(prompt) if role == 'researcher' else script[role])
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2, total_tokens=12))
        with patch.object(LLMService, '_initialize_client'):
            llm = LLMService()
        llm.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        w = ChatWorkflow(memory_service=helpers.FakeMemoryService(), search_service=helpers.FakeSearchService(),
                         embedding_service=SimpleNamespace(), llm_service=llm, strategy='team', trace_store=self.store)
        w.team_workflow = TeamWorkflow(llm, SimpleNamespace(web_available=False,
            rechercher=AsyncMock(side_effect=lambda query, **kwargs: ([doc(query, f'SECRETPASSAGE {query}')], {}))))
        return w

    async def test_records_each_agent_without_private_text(self):
        r = await self.workflow().run(ChatRequest(message='SECRETQUESTION', mode='documents', conversation_id='SECRETID'), user_id='alice@example.com')
        report = self.store.report(24)
        trace = report['traces'][0]
        self.assertEqual((trace['status'], trace['strategy'], trace['documents'], trace['citations_ok']), ('answered', 'team', 2, True))
        self.assertEqual(len(trace['calls']), r.evaluation['llm_calls'])
        self.assertEqual({c['agent'] for c in trace['calls']}, {'research_lead', 'researcher_1', 'researcher_2', 'evidence_judge', 'writer_agent', 'answer_evaluator'})
        self.assertEqual(report['tokens_by_agent']['researcher'], 48)
        for private in ('SECRET', 'alice', 'Alpha', 'Beta'):
            self.assertNotIn(private, json.dumps(report))

    async def test_failures_are_traced_and_storage_errors_never_break_an_answer(self):
        r = await self.workflow(fail=True).run(ChatRequest(message='Question?', mode='documents'), user_id='alice')
        trace = self.store.report(24)['traces'][0]
        self.assertEqual((trace['status'], trace['reason'], trace['calls'][0]['ok']), ('abstained', 'llm_unavailable', False))
        self.assertNotIn('provider-secret', json.dumps(trace))
        w = self.workflow()
        w.graph = SimpleNamespace(ainvoke=AsyncMock(side_effect=RuntimeError('crash')))
        with self.assertRaises(RuntimeError):
            await w.run(ChatRequest(message='Question?'), user_id='alice')
        self.assertEqual(self.store.report(24)['statuses'], {'abstained': 1, 'error': 1})
        with patch.object(self.store, '_connect', side_effect=sqlite3.OperationalError('disk full')):
            r = await self.workflow().run(ChatRequest(message='Question?', mode='documents'), user_id='alice')
        self.assertTrue(r.critic_passed)

    def test_old_traces_expire_and_periods_are_respected(self):
        trace = {'status': 'answered', 'calls': [], 'ms': 5, 'citations_ok': None, 'removed': 0, 'redacted': False}
        with patch('app.services.trace_store.time.time', return_value=1_000_000):
            self.store.save(trace)
        with patch('app.services.trace_store.time.time', return_value=1_000_000 + 2 * 86400):
            self.assertEqual((self.store.report(24)['questions'], self.store.report(72)['questions']), (0, 1))
        with patch('app.services.trace_store.time.time', return_value=1_000_000 + 31 * 86400):
            self.store.save(trace)
            self.assertEqual(self.store.report(24 * 60)['questions'], 1)
        self.assertEqual([percentile(range(1, 101), p) for p in (50, 95)], [50, 95])
        self.assertEqual((percentile([7], 95), percentile([], 50)), (7, None))

    def test_timeline_groups_durations_and_leaves_gaps(self):
        now = 10 * 86400 + 1800
        line = build_timeline([{'created_at': now, 'ms': 300}, {'created_at': now - 60, 'ms': 100}, {'created_at': now - 24 * 3600, 'ms': 50}], now, 24)
        self.assertEqual(line['points'], [{'start': 9 * 86400, 'questions': 1, 'p50_ms': 50, 'p95_ms': 50},
                                          {'start': 10 * 86400, 'questions': 2, 'p50_ms': 100, 'p95_ms': 300}])
        self.assertEqual((line['from'], line['to']), (9 * 86400, 10 * 86400 + 3600))
        self.assertEqual([build_timeline([], now, hours)['bucket_seconds'] for hours in (24, 168, 720)], [3600, 21600, 86400])

    def test_route_requires_a_session_and_an_admin_in_production(self):
        app = FastAPI()
        app.include_router(observability_router.router)
        app.dependency_overrides[get_application_services] = lambda: SimpleNamespace(traces=self.store)
        app.dependency_overrides[get_auth_service] = lambda: SimpleNamespace()
        client, url = TestClient(app), f'{settings.api_prefix}/observability'
        with patch.object(observability_router, 'IS_LOCAL_ENV', False):
            self.assertEqual(client.get(url).status_code, 401)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(email='user@example.com')
            self.assertEqual(client.get(url).status_code, 403)
            app.dependency_overrides[get_current_user] = lambda: UserResponse(email='admin@example.com', role='admin')
            body = client.get(url)
        self.assertEqual((body.status_code, body.json()['questions'], body.json()['calls_today'], body.json()['daily_call_limit']), (200, 0, 0, 50))
        self.assertEqual(client.get(url, params={'hours': 0}).status_code, 422)


if __name__ == '__main__':
    unittest.main()
