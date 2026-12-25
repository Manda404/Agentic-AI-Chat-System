"""The team splits, researches in parallel and evaluates; code guarantees permissions, privacy, budgets and termination."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agents.team_agents import split_sentences
from app.config.settings import settings
from app.models.chat_models import ChatRequest
from app.workflows.chat_workflow import ChatWorkflow
from app.workflows.team_workflow import TeamWorkflow
import test_langgraph_workflow as helpers
from test_autonomous_workflow import data, doc, web

ROLES = {'research lead': 'lead', 'autonomous research agent': 'researcher', 'evidence judge': 'judge',
         'answer evaluator': 'evaluator', 'sole writer': 'writer'}


def plan(*tasks, **extra):
    return {'goal': 'Compare the penalties', 'tasks': [{'question': q, 'source': s} for q, s in tasks], **extra}


def verdicts(*statuses):
    return {'verdicts': [{'task': i, 'status': s, 'feedback': '' if s == 'proven' else f'Find part {i}.'} for i, s in enumerate(statuses, 1)]}


def review(supported=(1,), unsupported=(), no_claim=(), complete=True, **extra):
    return {'supported': list(supported), 'unsupported': list(unsupported), 'no_claim': list(no_claim), 'complete': complete, **extra}


def research(prompt):
    """Default researcher: one search with its own question, then hand over."""
    item = data(prompt)
    if item['passages'] and not item['reviewer_feedback'] or 'write' in item['allowed_actions'] and item['previous_steps'][-1].get('query') == 'retry':
        return {'action': 'write'}
    action = next(a for a in item['allowed_actions'] if a.startswith('search'))
    return {'action': action, 'query': 'retry' if item['reviewer_feedback'] else item['question']}


ALPHA, BETA = ('Alpha penalty?', 'documents'), ('Beta penalty?', 'documents')


class TeamTests(unittest.IsolatedAsyncioTestCase):
    def workflow(self, plans, answers=('Answer [1].',), reviews=(review(),), judged=(), researcher=research, cap=14):
        p = patch.object(settings, 'team_max_llm_calls', cap)
        p.start()
        self.addCleanup(p.stop)
        script = {'lead': iter(plans), 'writer': iter(answers), 'evaluator': iter(reviews), 'judge': iter(judged)}
        self.prompts = {role: [] for role in ROLES.values()}

        async def generate(prompt, **kwargs):
            role = next(role for text, role in ROLES.items() if text in prompt)
            self.prompts[role].append(data(prompt))
            await asyncio.sleep(0)
            item = researcher(prompt) if role == 'researcher' else next(script[role])
            if isinstance(item, Exception):
                raise item
            return item if isinstance(item, str) else json.dumps(item)
        llm = SimpleNamespace(generate=AsyncMock(side_effect=generate))
        w = ChatWorkflow(memory_service=helpers.FakeMemoryService(), search_service=helpers.FakeSearchService(),
                         embedding_service=SimpleNamespace(), llm_service=llm, strategy='team')
        self.tools = SimpleNamespace(web_available=True, lire_passage=AsyncMock(), comparer_passages=AsyncMock(),
            rechercher=AsyncMock(side_effect=lambda query, **kwargs: ([doc(query, f'Fact about {query}')], {})),
            rechercher_web=AsyncMock(return_value=([web('w')], {})))
        w.team_workflow = TeamWorkflow(llm, self.tools)
        return w

    async def ask(self, w, message='Compare Alpha and Beta', mode='documents', **kwargs):
        return await w.run(ChatRequest(message=message, mode=mode, **kwargs), user_id='alice')

    async def test_simple_question_uses_one_researcher_and_no_judge(self):
        r = await self.ask(self.workflow([plan(ALPHA)]))
        self.assertTrue(r.critic_passed)
        self.assertEqual(r.evaluation['architecture'], 'team')
        self.assertEqual(r.evaluation['calls_by_role'], {'research_lead': 1, 'researcher': 2, 'writer_agent': 1, 'answer_evaluator': 1})
        self.assertEqual(self.tools.rechercher.await_args.kwargs['owner_id'], 'alice')

    async def test_researchers_run_in_parallel_and_every_part_reaches_the_writer(self):
        w = self.workflow([plan(ALPHA, BETA)], answers=['Alpha [1]. Beta [2].'], reviews=[review([1, 2])], judged=[verdicts('proven', 'proven')])
        both = asyncio.Barrier(2)  # Blocks forever unless both searches are in progress together.

        async def search(query, **kwargs):
            await both.wait()
            return [doc(query, f'Fact about {query}')], {}
        self.tools.rechercher.side_effect = search
        r = await asyncio.wait_for(self.ask(w), 5)
        self.assertTrue(r.critic_passed)
        self.assertEqual([item['id'] for item in self.prompts['writer'][0]['evidence']], ['Alpha penalty?', 'Beta penalty?'])
        self.assertEqual([task['status'] for task in r.evaluation['team']['tasks']], ['proven', 'proven'])
        # A researcher never sees the evidence of another one.
        self.assertFalse(any('Alpha' in str(p) and 'Beta' in str(p['passages']) for p in self.prompts['researcher']))

    async def test_judge_sends_back_only_the_researcher_concerned(self):
        w = self.workflow([plan(ALPHA, BETA)], answers=['Alpha [1]. Beta is unknown.'], reviews=[review([1], no_claim=[2])],
                          judged=[verdicts('proven', 'incomplete'), verdicts('proven', 'incomplete')])
        r = await self.ask(w)
        self.assertTrue(r.critic_passed)
        self.assertEqual([call.args[0] for call in self.tools.rechercher.await_args_list], ['Alpha penalty?', 'Beta penalty?', 'retry'])
        self.assertEqual({p['question'] for p in self.prompts['researcher'] if p['reviewer_feedback']}, {'Beta penalty?'})
        self.assertEqual(self.prompts['writer'][0]['research_status'][1], {'question': 'Beta penalty?', 'status': 'incomplete'})

    async def test_unsupported_sentence_is_corrected_then_removed(self):
        w = self.workflow([plan(ALPHA)], answers=['Right [1]. Wrong [1].', 'Right [1]. Fixed [1].'], reviews=[review([1], [2], feedback='Bad number.'), review([1, 2])])
        r = await self.ask(w)
        self.assertIn('Fixed', r.answer)
        self.assertEqual(self.prompts['writer'][1]['correction'], 'Bad number. Correct or remove: Wrong [1].')
        w = self.workflow([plan(ALPHA)], answers=['Right [1]. Wrong [1].', 'Right [1]. Still wrong [1].\nEnd [1].'], reviews=[review([1], [2]), review([1, 3], [2])])
        r = await self.ask(w)
        self.assertTrue(r.critic_passed)
        self.assertNotIn('wrong', r.answer.lower())
        self.assertIn('Right [1].', r.answer)
        self.assertIn('End [1].', r.answer)
        self.assertIn('1 statement(s) removed', r.answer)
        self.assertEqual(r.evaluation['answer_review']['removed'], 1)

    async def test_unreviewed_sentences_and_unproven_answers_are_never_published(self):
        cases = {'skips a sentence': [review([1])] * 9, 'invalid json': ['no'] * 9, 'nothing supported': [review([], [1, 2])] * 9,
                 'incomplete': [review([1, 2], complete=False)] * 9, 'always more research': [review([1], [2], complete=False, research_task=1)] * 9}
        for name, reviews in cases.items():
            with self.subTest(name):
                r = await self.ask(self.workflow([plan(ALPHA)], answers=['Draft one [1]. Draft two [1].'] * 9, reviews=reviews))
                self.assertFalse(r.critic_passed)
                self.assertNotIn('Draft', r.answer)
                self.assertLessEqual(r.evaluation['llm_calls'], 14)

    async def test_evaluator_can_request_new_evidence(self):
        w = self.workflow([plan(ALPHA)], answers=['Old [1].', 'New [1][2].'], reviews=[review(complete=False, feedback='Find the cap.', research_task=1), review()])
        r = await self.ask(w)
        self.assertIn('New', r.answer)
        self.assertEqual(len(self.prompts['writer'][1]['evidence']), 2)
        self.assertEqual(self.prompts['writer'][1]['previous_answer'], '')  # Citation labels may have changed.

    async def test_budget_always_leaves_calls_to_write_and_evaluate(self):
        tasks = [(f'Part {i}?', 'documents') for i in range(3)]
        def greedy(prompt):
            item = data(prompt)
            return {'action': 'search_documents', 'query': f"{item['question']} {len(item['previous_steps'])}"}
        for cap in (8, 9, 14, 24):
            with self.subTest(cap=cap):
                w = self.workflow([plan(*tasks)], judged=[verdicts('incomplete', 'incomplete', 'incomplete')] * 9, researcher=greedy, cap=cap)
                r = await self.ask(w)
                self.assertTrue(r.critic_passed, r.evaluation)
                self.assertLessEqual(r.evaluation['llm_calls'], cap)
                self.assertGreaterEqual(self.tools.rechercher.await_count, 3)

    async def test_invalid_or_forbidden_plan_falls_back_to_the_question(self):
        w = self.workflow(['not json', plan(('Leak?', 'web'))])
        r = await self.ask(w, mode='documents')
        self.assertTrue(r.critic_passed)
        self.assertEqual(self.tools.rechercher.await_args.args[0], 'Compare Alpha and Beta')
        w = self.workflow(['not json', 'not json'])
        await self.ask(w, mode='auto')
        self.tools.rechercher_web.assert_not_awaited()

    async def test_mixed_mode_tries_both_sources(self):
        w = self.workflow([plan(ALPHA)], answers=['Both [1][2].'], judged=[verdicts('proven', 'proven')])
        r = await self.ask(w, mode='mixed')
        self.assertEqual(r.evaluation['source_status'], {'documents': 'available', 'web': 'available'})

    async def test_private_content_never_reaches_the_web(self):
        # Through the conversation read by the lead.
        w = self.workflow([plan(('Alpha SECRETCLIENT news?', 'web'))])
        await self.ask(w, message='Alpha news', mode='web', history=[{'role': 'assistant', 'content': 'SECRETCLIENT owes money.'}])
        self.assertEqual(self.tools.rechercher_web.await_args.args[0], 'Alpha news')
        # Through the feedback of the judge, who reads the private documents.
        def leaking(prompt):
            item = data(prompt)
            if item['reviewer_feedback']:
                return {'action': 'search_web', 'query': 'Alpha SECRETCLIENT'}
            return research(prompt)
        w = self.workflow([plan(ALPHA, ('Beta?', 'web'))], judged=[verdicts('proven', 'incomplete')] * 2, researcher=leaking)
        await self.ask(w, mode='auto')
        queries = [call.args[0] for call in self.tools.rechercher_web.await_args_list]
        self.assertEqual(len(queries), 2)
        self.assertEqual(queries[1], 'Alpha')

    async def test_revoked_access_and_provider_failure_stop_the_whole_team(self):
        steps = lambda prompt: {'action': 'read', 'passages': ['P1']} if data(prompt)['passages'] else research(prompt)
        w = self.workflow([plan(ALPHA, BETA)], researcher=steps)
        self.tools.lire_passage.side_effect = PermissionError('revoked')
        r = await self.ask(w)
        self.assertEqual(r.evaluation['answer']['reason'], 'passage_unavailable')
        self.assertEqual(self.prompts['writer'], [])
        w = self.workflow([plan(ALPHA, BETA)], researcher=lambda prompt: RuntimeError('provider-secret'))
        r = await self.ask(w)
        self.assertEqual(r.evaluation['answer']['reason'], 'llm_unavailable')
        self.assertNotIn('provider-secret', r.model_dump_json())

    async def test_nothing_found_abstains_and_ambiguity_asks_once(self):
        w = self.workflow([plan(ALPHA, BETA)])
        self.tools.rechercher.side_effect = lambda query, **kwargs: ([], {})
        r = await self.ask(w)
        self.assertEqual(r.evaluation['answer']['status'], 'abstained')
        self.assertEqual(self.prompts['writer'], [])
        question = {'ask_user': 'Which contracts?'}
        r = await self.ask(self.workflow([question]), message='Compare them')
        self.assertEqual((r.answer, r.critic_passed, r.evaluation['llm_calls']), ('Which contracts?', True, 1))
        r = await self.ask(self.workflow([question, plan(ALPHA)]), history=[{'role': 'assistant', 'content': 'Which contracts?'}])
        self.assertEqual(r.evaluation['answer']['status'], 'answered')

    async def test_timeout_is_explicit(self):
        w = self.workflow([plan(ALPHA)])

        async def slow(query, **kwargs):
            await asyncio.sleep(5)
        self.tools.rechercher.side_effect = slow
        with patch.object(settings, 'documentary_agent_timeout_seconds', .05):
            self.assertEqual((await self.ask(w)).evaluation['answer']['reason'], 'agent_timeout')

    def test_sentences_keep_citations_and_list_numbers(self):
        body, spans = split_sentences('Intro. [1] Rate is 1.9 days.\n1. First [2].\n2. See Art. 5 here.\n\nSources:\n- [1] X')
        self.assertEqual([body[a:b] for a, b in spans], ['Intro. [1] Rate is 1.9 days.', '1. First [2].', '2. See Art. 5 here.'])


if __name__ == '__main__':
    unittest.main()
