"""Autonomous loop: decide, act, observe, and repeat until the evidence is enough; then write and verify.

The model chooses the steps. Code enforces sources, permissions, privacy, budgets and termination.
"""
import asyncio
import json
import re
import time
import traceback
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.autonomous_agent import AutonomousAgent
from app.agents.evidence_research_agent import run_evidence_tool
from app.agents.evidence_verification_agent import EvidenceVerificationAgent
from app.agents.writer_agent import WriterAgent
from app.config.settings import settings
from app.logger import logger
from app.models.chat_models import AgentResult, ToolResult
from app.services.agent_budget import AgentBudget, AgentBudgetExceeded
from app.services.llm_service import generation_failure_reason
from app.services.news_intent import news_time_range
from app.services.progress import report_progress
from app.workflows.specialist_workflow import build_evidence

MAX_PASSAGES = 12
MAX_WEB_SEARCHES = 3
RESERVE = 2  # One answer and one review must always remain affordable.
TOOLS = {'search_documents': 'rechercher', 'search_web': 'rechercher_web', 'read': 'lire_passage', 'compare': 'comparer_passages'}


def public_query(query, question, web_documents):
    """Keep only words the user typed or that are already public, so private content cannot leak into a web search."""
    public = ' '.join([question, *(f'{doc.title} {doc.snippet}' for doc in web_documents)])
    allowed = set(re.findall(r'\w+', public.lower()))
    return ' '.join(word for word in re.findall(r'\w+', query) if word.lower() in allowed) or question[:500]


def research_is_late(started):
    """Research must leave time to write and review."""
    return time.perf_counter() - started > settings.documentary_agent_timeout_seconds * 0.6


async def run_bounded(state, execution):
    """Run a research graph within the time limit and turn every failure into an explicit reason."""
    try:
        async with asyncio.timeout(settings.documentary_agent_timeout_seconds):
            await execution
    except TimeoutError:
        state.metadata['answer_failure'] = 'agent_timeout'
    except AgentBudgetExceeded:
        state.metadata['answer_failure'] = 'agent_budget_exhausted'
    except ValueError:
        state.metadata['answer_failure'] = 'invalid_agent_action'
    except Exception as exc:
        # Location only: a full traceback could log private passages.
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        logger.bind(conversation_id=state.conversation_id, error_type=type(exc).__name__,
                    location=f'{frame.filename}:{frame.lineno}').error('Research workflow stopped.')
        state.metadata.setdefault('answer_failure', generation_failure_reason(exc))


class AutonomousState(TypedDict):
    state: object
    budget: object
    started: float
    ledger: dict          # document_id -> passage, in discovery order
    rounds: list          # document ids returned by each search
    opened: set
    selected: list
    queries: set
    searched: set         # source types already tried
    observations: list
    feedback: str | None
    invalid: int
    decision: object
    target: str


class AutonomousWorkflow:
    reserve = RESERVE

    def __init__(self, llm, tools):
        self.llm, self.tools = llm, tools
        self.agent, self.writer, self.verifier = AutonomousAgent(), WriterAgent(), EvidenceVerificationAgent()
        graph = StateGraph(AutonomousState)
        handlers = {'decide': self._decide, 'act': self._act, 'write': self._write, 'verify': self._verify}
        for name, handler in handlers.items():
            graph.add_node(name, handler)
        graph.add_edge(START, 'decide')
        for name in handlers:
            graph.add_conditional_edges(name, lambda ctx: ctx['target'], {**{k: k for k in handlers}, 'end': END})
        self.graph = graph.compile()

    def _event(self, state, sender, recipient, message):
        state.evaluation.setdefault('collaboration', []).append({'from': sender, 'to': recipient, 'message': message})

    @staticmethod
    def _web_searches(ctx):
        return sum(domain == 'web' for domain, _ in ctx['queries'])

    def _sources(self, state):
        mode = state.metadata.get('request_mode', 'auto')
        sources = {'documents': {'documents'}, 'web': {'web'}}.get(mode, {'documents', 'web'})
        return sources if self.tools.web_available else sources - {'web'}

    def _allowed(self, ctx):
        state, sources, ledger = ctx['state'], self._sources(ctx['state']), ctx['ledger']
        allowed = []
        if 'documents' in sources:
            allowed.append('search_documents')
        if 'web' in sources and self._web_searches(ctx) < MAX_WEB_SEARCHES:
            allowed.append('search_web')
        if any(not key.startswith('web:') and key not in ctx['opened'] for key in ledger):
            allowed.append('read')
        if len(ledger) >= 2:
            allowed.append('compare')
        # An explicit mixed request must try both sources before answering.
        complete = state.metadata.get('request_mode') != 'mixed' or sources <= ctx['searched']
        if ledger and complete:
            allowed.append('write')
        if ctx['searched'] and complete:
            allowed.append('stop')
        previous = next((m.get('content', '') for m in reversed(state.conversation_context) if m.get('role') == 'assistant'), '')
        # Never answer a clarification with another clarification.
        if not ledger and not previous.rstrip().endswith('?'):
            allowed.append('ask_user')
        return allowed

    def _finish_research(self, ctx):
        """Write with what was found, or abstain."""
        if not ctx['ledger']:
            ctx['state'].metadata.setdefault('answer_failure', 'no_evidence')
        ctx['target'] = 'write' if ctx['ledger'] else 'end'
        return ctx

    async def _decide(self, ctx):
        state, budget = ctx['state'], ctx['budget']
        if budget.remaining <= self.reserve or research_is_late(ctx['started']):
            return self._finish_research(ctx)
        report_progress('planning', 'Choosing the next step…')
        labels = {f'P{i}': doc for i, doc in enumerate(ctx['ledger'].values(), 1)}
        try:
            decision = await self.agent.run(state, budget, self._allowed(ctx), labels, ctx['opened'],
                                            ctx['observations'], ctx['feedback'])
        except ValueError as exc:  # Includes Pydantic validation; provider errors are not caught here.
            ctx['invalid'] += 1
            logger.bind(conversation_id=state.conversation_id, error_type=type(exc).__name__).warning('Autonomous decision rejected.')
            ctx['observations'].append({'success': False, 'error': 'Invalid action. Return one JSON object using allowed_actions and known passage ids.'})
            if ctx['invalid'] < 2:
                ctx['target'] = 'decide'
                return ctx
            if not ctx['ledger']:
                state.metadata['answer_failure'] = 'invalid_agent_action'
            return self._finish_research(ctx)
        ctx['invalid'] = 0
        # Fixed before any passage is seen, so evidence cannot rewrite the goal.
        if decision.goal and not ctx['searched']:
            state.metadata.setdefault('objective', decision.goal)
        ctx['decision'] = decision
        ids = [labels[label].document_id for label in decision.passages or []]
        missing = f" Still missing: {'; '.join(decision.missing)[:300]}" if decision.missing else ''
        detail = decision.query or decision.question or ', '.join(labels[label].title for label in decision.passages or [])
        self._event(state, 'Agent', {'write': 'Writer', 'ask_user': 'User', 'stop': 'User'}.get(decision.action, 'Tools'),
                    f"{decision.action}{': ' + detail if detail else ''}.{missing}")
        if decision.action == 'ask_user':
            state.metadata['clarification_requested'] = True
            state.draft_answer = decision.question
            ctx['target'] = 'end'
        elif decision.action == 'stop':
            state.metadata['answer_failure'] = 'insufficient_evidence'
            ctx['target'] = 'end'
        elif decision.action == 'write':
            ctx['selected'] = ids
            ctx['target'] = 'write'
        else:
            ctx['target'] = 'act'
        return ctx

    async def _act(self, ctx):
        state, ledger, decision = ctx['state'], ctx['ledger'], ctx['decision']
        ctx['target'] = 'decide'
        action, domain = decision.action, 'web' if decision.action == 'search_web' else 'documents'
        labels = {f'P{i}': key for i, key in enumerate(ledger, 1)}
        ids = [labels[label] for label in decision.passages or []]
        query = decision.query
        # A team researcher works on a sub-question; only the user's own words are known to be public.
        user_question = state.metadata.get('user_question', state.user_message)
        observation = {'action': action, 'query': query, 'passages': decision.passages, 'success': False}
        ctx['observations'].append(observation)
        if action.startswith('search'):
            if domain == 'web' and (state.conversation_context or state.metadata.get('private_context') or any(not key.startswith('web:') for key in ledger)):
                query = observation['query'] = public_query(query, user_question,
                                                            [doc for key, doc in ledger.items() if key.startswith('web:')])
            key = (domain, ' '.join(re.findall(r'\w+', query.lower())))
            if key in ctx['queries']:
                observation['error'] = 'This search was already done. Change the words, the source or the action.'
                return ctx
            ctx['queries'].add(key)
            ctx['searched'].add(domain)
        report_progress('research', f"{action.replace('_', ' ')}{': ' + query if query else ''}")
        try:
            docs, comparison = await run_evidence_tool(self.tools, 'search' if action.startswith('search') else action, state, ledger,
                domain=domain, query=query, passage_ids=ids, time_range=news_time_range(user_question) if domain == 'web' else None)
        except PermissionError:
            # Never continue using a cached excerpt after access revocation.
            state.metadata['answer_failure'] = 'passage_unavailable'
            raise
        except Exception as exc:
            logger.bind(tool=TOOLS[action], error_type=type(exc).__name__).warning('Autonomous tool failed.')
            observation['error'] = 'tool_unavailable'
        else:
            new = [doc for doc in docs if doc.document_id not in ledger]
            for doc in docs:
                # A repeated search must not replace a passage already opened in full.
                if (doc.document_id in ledger and not (action.startswith('search') and doc.document_id in ctx['opened'])
                        or doc.document_id not in ledger and len(ledger) < MAX_PASSAGES):
                    ledger[doc.document_id] = doc
            if action.startswith('search'):
                ctx['rounds'].append([doc.document_id for doc in docs if doc.document_id in ledger])
            else:
                ctx['opened'].update(ids)
            observation.update(success=True, results=len(docs), new_passages=len(new))
            if comparison is not None:
                observation['comparison'] = {key: value for key, value in comparison.items() if key != 'passage_ids'}
            report_progress('evidence', f'{len(docs)} passages returned, {len(new)} new.')
        state.tool_results.append(ToolResult(tool=TOOLS[action], success=observation['success'],
            output=json.dumps(observation, ensure_ascii=False), metadata={'agent': self.agent.name, **observation}))
        return ctx

    def _ordered(self, ctx):
        """Agent's choice first, then opened passages, then the best hit of each search in turn."""
        order = [*ctx['selected'], *(key for key in ctx['ledger'] if key in ctx['opened'])]
        for i in range(max(map(len, ctx['rounds']), default=0)):
            order += [ids[i] for ids in ctx['rounds'] if i < len(ids)]
        return [ctx['ledger'][key] for key in dict.fromkeys(order)]

    async def _write(self, ctx):
        state = ctx['state']
        report_progress('drafting', 'Writing one answer from the collected evidence…')
        if not state.metadata.get('collaboration_request'):
            both = state.metadata.get('request_mode') == 'mixed' or len(ctx['searched']) == 2
            build_evidence(state, self._ordered(ctx), 'both' if both else next(iter(ctx['searched'])))
            if not state.selected_documents:
                state.metadata['answer_failure'] = 'no_evidence'
                ctx['target'] = 'end'
                return ctx
        await self.writer.run(state, ctx['budget'])
        self._event(state, 'Writer', 'Verifier', 'Candidate answer written from the evidence.')
        ctx['target'] = 'verify'
        return ctx

    async def _verify(self, ctx):
        state, budget = ctx['state'], ctx['budget']
        report_progress('verification', 'Reviewing the answer against evidence…')
        review = await self.verifier.run(state, budget)
        ctx['target'] = 'end'
        recipient = 'Local checks'
        if not review.approved:
            state.metadata.pop('collaboration_request', None)
            if review.next_step == 'revise' and budget.remaining >= RESERVE:
                state.metadata['collaboration_request'] = review.feedback
                ctx['target'], recipient = 'write', 'Writer'
                report_progress('correction', 'A writing correction was requested…')
            elif review.next_step == 'research' and budget.remaining > RESERVE:
                # New evidence renumbers the sources, so the old draft must not be revised.
                ctx['feedback'], state.draft_answer, ctx['selected'] = review.feedback, None, []
                ctx['target'], recipient = 'decide', 'Agent'
                report_progress('correction', 'More evidence is needed; resuming the research…')
            else:
                state.metadata['answer_failure'] = 'insufficient_evidence' if review.next_step == 'research' else 'agent_review_rejected'
        self._event(state, 'Verifier', recipient, review.feedback)
        return ctx

    async def run(self, state):
        budget = AgentBudget(self.llm, state, settings.autonomous_max_llm_calls)
        ctx = AutonomousState(state=state, budget=budget, started=time.perf_counter(), ledger={}, rounds=[], opened=set(),
            selected=[], queries=set(), searched=set(), observations=[], feedback=None, invalid=0,
            decision=None, target='decide')
        try:
            if not self._sources(state):
                state.metadata['answer_failure'] = 'web_search_unconfigured'
                return
            await run_bounded(state, self.graph.ainvoke(ctx, {'recursion_limit': 3 * budget.limit + 10}))
        finally:
            state.evaluation.update(llm_calls=budget.calls, llm_call_budget=budget.limit)
            state.evaluation['autonomous_agent'] = {'steps': len(ctx['observations']), 'searches': len(ctx['queries']),
                'web_searches': self._web_searches(ctx), 'passages': len(ctx['ledger'])}
            state.record_result(AgentResult(agent=self.agent.name, output=f"{len(ctx['ledger'])} passages collected in {len(ctx['observations'])} steps.",
                                            metadata=state.evaluation['autonomous_agent']))
            state.plan = ['decide', 'act', 'observe', 'write', 'verify']
