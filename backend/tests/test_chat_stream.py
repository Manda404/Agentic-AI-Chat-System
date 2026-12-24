"""Live delivery, cancellation, isolation and compatibility without external providers."""
import asyncio
import json
import unittest
from types import SimpleNamespace

from app.models.chat_models import ChatRequest, ChatResponse
from app.services.chat_stream import stream_chat
from app.services.progress import report_progress, progress_sink
from app.config.settings import settings
from unittest.mock import AsyncMock, patch
import test_specialist_workflow as team_helpers


def decode(frame):
    lines = frame.splitlines()
    return lines[0][7:], json.loads(lines[1][6:])


class ChatStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_arrives_before_workflow_finishes_and_disconnect_cancels(self):
        cancelled = asyncio.Event()
        async def run(request, user_id):
            try:
                report_progress('research', 'Searching passages…')
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        stream = stream_chat(SimpleNamespace(run=run), ChatRequest(message='Question'), 'alice')
        await anext(stream)
        event, payload = decode(await asyncio.wait_for(anext(stream), 1))
        self.assertEqual(event, 'progress')
        self.assertEqual(payload['stage'], 'research')
        self.assertFalse(cancelled.is_set())
        await stream.aclose()
        self.assertTrue(cancelled.is_set())
        self.assertIsNone(progress_sink.get())

    async def test_concurrent_streams_do_not_share_progress(self):
        async def run(request, user_id):
            await asyncio.sleep(0)
            report_progress('research', user_id)
            return ChatResponse(conversation_id=user_id, route='rag', answer=user_id,
                                agents_used=[], agent_results=[])
        async def collect(user):
            return [decode(frame) async for frame in stream_chat(
                SimpleNamespace(run=run), ChatRequest(message='Question'), user)]
        alice, bob = await asyncio.gather(collect('alice'), collect('bob'))
        for user, events in [('alice', alice), ('bob', bob)]:
            self.assertEqual(events[1][1]['message'], user)
            self.assertEqual(events[-1][0], 'result')
            self.assertEqual(events[-1][1]['answer'], user)

    async def test_failure_is_terminal_and_does_not_expose_exception(self):
        async def run(*args, **kwargs):
            raise RuntimeError('secret provider details')
        frames = [frame async for frame in stream_chat(SimpleNamespace(run=run), ChatRequest(message='Q'), 'alice')]
        self.assertEqual(decode(frames[-1])[0], 'error')
        self.assertNotIn('secret', ''.join(frames))

    async def test_real_graph_streams_stages_and_preserves_final_contract(self):
        workflow, _ = team_helpers.SpecialistTests().workflow()
        with patch.object(settings, 'agent_llm_verification', True):
            events = [decode(frame) async for frame in stream_chat(
                workflow, ChatRequest(message='Combien de jours ?', mode='documents'), 'alice')]
        stages = [data['stage'] for kind, data in events if kind == 'progress']
        for stage in ['planning', 'research', 'evidence', 'drafting', 'verification', 'validation', 'finalizing']:
            self.assertIn(stage, stages)
        self.assertLess(stages.index('drafting'), stages.index('verification'))
        kind, result = events[-1]
        self.assertEqual(kind, 'result')
        self.assertTrue(result['critic_passed'])
        self.assertEqual(result['evaluation']['llm_calls'], 4)
        self.assertTrue(result['evaluation']['collaboration'])

    async def test_general_route_does_not_announce_documentary_team(self):
        workflow, _ = team_helpers.SpecialistTests().workflow()
        workflow.llm_service.summarize = AsyncMock(return_value='General answer')
        events = [decode(frame) async for frame in stream_chat(
            workflow, ChatRequest(message='Explain gravity', mode='general'), 'alice')]
        stages = [data['stage'] for kind, data in events if kind == 'progress']
        self.assertIn('answer', stages)
        self.assertNotIn('research', stages)
        self.assertNotIn('verification', stages)

    async def test_correction_announces_second_drafting_pass(self):
        workflow, _ = team_helpers.SpecialistTests().workflow()
        workflow.llm_service.generate.side_effect = [
            '{"action":"search","query":"q"}', '{"action":"finish"}', 'Cinq jours [1].',
            '{"approved":false,"feedback":"Correct the number.","next_step":"revise"}',
            'Deux jours [1].', '{"approved":true,"feedback":"Supported."}']
        with patch.object(settings, 'agent_llm_verification', True):
            events = [decode(frame) async for frame in stream_chat(
                workflow, ChatRequest(message='Combien ?', mode='documents'), 'alice')]
        stages = [data['stage'] for kind, data in events if kind == 'progress']
        self.assertEqual(stages.count('correction'), 1)
        self.assertEqual(stages.count('drafting'), 2)
        self.assertEqual(stages.count('verification'), 2)
        self.assertEqual(events[-1][0], 'result')


class ChatStreamRouteTests(unittest.TestCase):
    def test_auth_validation_sse_and_existing_json_endpoint(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from unittest.mock import AsyncMock
        from app.routers.chat_router import router
        from app.dependencies.auth_dependencies import get_current_user
        from app.dependencies.services import get_chat_workflow, get_auth_service
        from app.models.auth_models import UserResponse

        app = FastAPI()
        app.include_router(router)
        response = ChatResponse(conversation_id='test', route='general', answer='Hello',
                                agents_used=[], agent_results=[])
        workflow = SimpleNamespace(run=AsyncMock(return_value=response))
        app.dependency_overrides[get_chat_workflow] = lambda: workflow
        app.dependency_overrides[get_auth_service] = lambda: SimpleNamespace()
        with TestClient(app) as client:
            self.assertEqual(client.post('/api/v1/chat/stream', json={'message': 'Hello'}).status_code, 401)
            workflow.run.assert_not_awaited()
            app.dependency_overrides[get_current_user] = lambda: UserResponse(email='alice@example.com')
            self.assertEqual(client.post('/api/v1/chat/stream', json={}).status_code, 422)
            result = client.post('/api/v1/chat/stream', json={'message': 'Hello'})
            self.assertEqual(result.status_code, 200)
            self.assertIn('text/event-stream', result.headers['content-type'])
            self.assertEqual(result.headers['x-accel-buffering'], 'no')
            events = [decode(frame) for frame in result.text.strip().split('\n\n')]
            self.assertEqual(events[-1], ('result', response.model_dump(mode='json')))
            self.assertEqual(workflow.run.call_args.kwargs['user_id'], 'alice@example.com')
            legacy = client.post('/api/v1/chat', json={'message': 'Hello'})
            self.assertEqual(legacy.json(), response.model_dump(mode='json'))
