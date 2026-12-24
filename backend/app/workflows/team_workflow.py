"""Team of RAG agents: a lead splits the question, researchers work in parallel, a judge checks the evidence
of each part, one writer answers and an evaluator checks the answer sentence by sentence.

Each researcher is the autonomous loop limited to one sub-question and one source.
Code enforces sources, permissions, privacy, budgets and termination.
"""
import asyncio
import re
import time
from itertools import zip_longest
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.team_agents import AnswerEvaluatorAgent, EvidenceJudgeAgent, ResearchLeadAgent, split_sentences
from app.agents.writer_agent import WriterAgent
from app.config.settings import settings
from app.logger import logger
from app.models.chat_models import AgentResult
from app.models.research_models import ResearchTask
from app.services.agent_budget import AgentBudget, BudgetShare
from app.services.progress import report_progress
from app.services.trace_store import agent_label
from app.state import GraphState
from app.workflows.autonomous_workflow import AutonomousState, AutonomousWorkflow, research_is_late, run_bounded
from app.workflows.specialist_workflow import build_evidence

MAX_FOLLOW_UPS = 2
FINISH = 2  # One answer and one evaluation must always remain affordable.


class Researcher(AutonomousWorkflow):
    """Collects evidence for one sub-question. It never writes, evaluates or talks to the user."""
    reserve = 0  # The BudgetShare already protects the calls of the other roles.

    def __init__(self, llm, tools):
        super().__init__(llm, tools)
        self.agent.name = 'researcher'

    def _event(self, state, sender, recipient, message):
        super()._event(state, state.metadata['agent_label'], 'Tools' if recipient == 'Tools' else 'Evidence judge', message)

    def _allowed(self, ctx):
        return [action for action in super()._allowed(ctx) if action != 'ask_user']

    async def _write(self, ctx):
        ctx['target'] = 'end'
        return ctx


class TeamState(TypedDict):
    state: object
    budget: object
    started: float
    tasks: dict           # number -> {'task', 'research', 'status', 'feedback'}
    pending: list         # task numbers to research next
    follow_ups: int
    corrected: bool
    target: str


class TeamWorkflow:
    def __init__(self, llm, tools):
        self.llm, self.tools = llm, tools
        self.lead, self.judge, self.evaluator = ResearchLeadAgent(), EvidenceJudgeAgent(), AnswerEvaluatorAgent()
        self.researcher, self.writer = Researcher(llm, tools), WriterAgent()
        graph = StateGraph(TeamState)
        handlers = {'plan': self._plan, 'research': self._research, 'judge': self._judge,
                    'write': self._write, 'evaluate': self._evaluate}
        for name, handler in handlers.items():
            graph.add_node(name, handler)
        graph.add_edge(START, 'plan')
        for name in handlers:
            graph.add_conditional_edges(name, lambda ctx: ctx['target'], {**{k: k for k in handlers}, 'end': END})
        self.graph = graph.compile()

    def _event(self, state, sender, recipient, message):
        state.evaluation.setdefault('collaboration', []).append({'from': sender, 'to': recipient, 'message': message})

    def _rejected(self, state, agent, exc):
        logger.bind(conversation_id=state.conversation_id, agent=agent, error_type=type(exc).__name__).warning('Team decision rejected.')

    async def _plan(self, ctx):
        state, sources, mode = ctx['state'], self.researcher._sources(ctx['state']), ctx['state'].metadata.get('request_mode', 'auto')
        report_progress('planning', 'Splitting the question into research tasks…')
        previous = next((m.get('content', '') for m in reversed(state.conversation_context) if m.get('role') == 'assistant'), '')
        plan = None
        for _ in range(2):
            try:
                plan = await self.lead.run(state, ctx['budget'], sources, not previous.rstrip().endswith('?'))
                break
            except ValueError as exc:  # Includes Pydantic validation; provider errors are not caught here.
                self._rejected(state, self.lead.name, exc)
        if plan and plan.ask_user:
            state.metadata['clarification_requested'] = True
            state.draft_answer = plan.ask_user
            self._event(state, 'Lead', 'User', plan.ask_user)
            return ctx | {'target': 'end'}
        # Without a valid plan, research the question as asked. In auto mode it is then not sent to the web.
        fallback = sources if mode == 'mixed' or 'documents' not in sources else {'documents'}
        tasks = plan.tasks if plan else [ResearchTask(question=state.user_message[:400], source=source) for source in sorted(fallback)]
        goal = plan and plan.goal or state.user_message[:500]
        state.metadata['objective'] = goal
        tasks = list({(task.question.lower(), task.source): task for task in tasks}.values())
        # An explicit mixed request must try both sources before answering.
        missing = sources - {task.source for task in tasks} if mode == 'mixed' else set()
        tasks = [*tasks[:3 - len(missing)], *(ResearchTask(question=goal[:400], source=source) for source in sorted(missing))]
        for number, task in enumerate(tasks, 1):
            child = GraphState(conversation_id=state.conversation_id, user_message=task.question,
                metadata={'user_id': state.metadata.get('user_id'), 'request_mode': task.source, 'objective': task.question,
                          'agent_label': f'Researcher {number}', 'user_question': state.user_message,
                          # The lead read the conversation, so its words may be private.
                          'private_context': bool(state.conversation_context)},
                tool_results=state.tool_results, retrieval_metrics=state.retrieval_metrics,
                evaluation={'collaboration': state.evaluation.setdefault('collaboration', [])})
            ctx['tasks'][number] = {'task': task, 'status': 'not_reviewed', 'feedback': None,
                'research': AutonomousState(state=child, budget=None, started=ctx['started'], ledger={}, rounds=[], opened=set(),
                    selected=[], queries=set(), searched=set(), observations=[], feedback=None, invalid=0, decision=None, target='decide')}
            self._event(state, 'Lead', f'Researcher {number}', f'[{task.source}] {task.question}')
        ctx['pending'] = list(ctx['tasks'])
        ctx['target'] = 'research'
        return ctx

    async def _research_one(self, number, item, budget):
        agent_label.set(f'researcher_{number}')  # Each researcher runs in its own task, so the label stays local.
        research, child = item['research'], item['research']['state']
        child.metadata.pop('answer_failure', None)
        if item['feedback']:
            # Reviewers read every passage, so their feedback may quote private documents.
            child.metadata['private_context'] = True
        research.update(budget=budget, feedback=item['feedback'], selected=[], invalid=0, target='decide')
        item['research'] = await self.researcher.graph.ainvoke(research, {'recursion_limit': 3 * budget.limit + 10})

    async def _research(self, ctx):
        state, budget, tasks = ctx['state'], ctx['budget'], ctx['tasks']
        report_progress('research', f"{len(ctx['pending'])} researcher(s) at work…")
        several, count = len(tasks) > 1, len(ctx['pending'])
        # Keep the final calls, the judge, and in the first round one targeted follow-up with its own review.
        reserve = FINISH + several
        if several and not ctx['follow_ups'] and budget.remaining - reserve - 2 >= count:
            reserve += 2
        share = max(1, min(3 if several else 4, (budget.remaining - reserve) // count))
        try:
            # A TaskGroup cancels the other researchers on failure, so no call is spent for nothing.
            async with asyncio.TaskGroup() as group:
                for number in ctx['pending']:
                    group.create_task(self._research_one(number, tasks[number], BudgetShare(budget, share, reserve)))
        except ExceptionGroup as group:
            failure = next((exc for exc in group.exceptions if isinstance(exc, PermissionError)), group.exceptions[0])
            if isinstance(failure, PermissionError):
                state.metadata['answer_failure'] = 'passage_unavailable'
            raise failure
        ctx['pending'] = []
        usable = self._usable(ctx)
        if not usable:
            failures = [item['research']['state'].metadata.get('answer_failure') for item in tasks.values()]
            state.metadata['answer_failure'] = next(filter(None, failures), 'no_evidence')
            ctx['target'] = 'end'
        else:
            ctx['target'] = 'judge' if several else 'write'
        return ctx

    @staticmethod
    def _usable(ctx):
        """Tasks whose researcher found passages and did not conclude that the answer cannot be found."""
        return {number: item for number, item in ctx['tasks'].items()
                if item['research']['ledger'] and not item['research']['state'].metadata.get('answer_failure')}

    def _follow_up(self, ctx, numbers, feedback, sender):
        """Send only the concerned researchers back, if calls and time allow it."""
        extra = FINISH + (len(ctx['tasks']) > 1) + 1
        if not numbers or ctx['follow_ups'] >= MAX_FOLLOW_UPS or ctx['budget'].remaining < extra or research_is_late(ctx['started']):
            return False
        ctx['follow_ups'] += 1
        ctx['pending'] = numbers[:ctx['budget'].remaining - extra + 1]
        for number in ctx['pending']:
            ctx['tasks'][number]['feedback'] = feedback[number]
            self._event(ctx['state'], sender, f'Researcher {number}', feedback[number])
        ctx['target'] = 'research'
        report_progress('correction', f"More evidence is needed for {len(ctx['pending'])} task(s)…")
        return True

    async def _judge(self, ctx):
        state, usable = ctx['state'], self._usable(ctx)
        ctx['target'] = 'write'
        feedback = {}
        for number, item in ctx['tasks'].items():
            item['status'] = 'not_reviewed' if number in usable else 'not_found'
            if number not in usable:
                feedback[number] = 'No usable passage was found. Use different words.'
        if ctx['budget'].remaining <= FINISH:
            return ctx
        report_progress('verification', 'Judging the evidence of each part…')
        try:
            verdicts = await self.judge.run(state, ctx['budget'], {
                number: (item['task'].question, self.researcher._ordered(item['research'])) for number, item in usable.items()})
        except ValueError as exc:
            # The answer is still evaluated sentence by sentence before publication.
            self._rejected(state, self.judge.name, exc)
            return ctx
        for verdict in verdicts:
            ctx['tasks'][verdict.task]['status'] = verdict.status
            if verdict.status != 'proven':
                feedback[verdict.task] = verdict.feedback or 'The evidence is not sufficient. Search with different words.'
        # The judge asks once; a remaining gap is then stated in the answer.
        if ctx['follow_ups'] or not self._follow_up(ctx, sorted(feedback), feedback, 'Evidence judge'):
            self._event(state, 'Evidence judge', 'Writer', '; '.join(f"part {n}: {item['status'].replace('_', ' ')}" for n, item in ctx['tasks'].items()))
        return ctx

    async def _write(self, ctx):
        state, tasks = ctx['state'], ctx['tasks']
        report_progress('drafting', 'Writing one answer from the collected evidence…')
        if not state.metadata.get('collaboration_request'):
            usable = [item['research'] for item in self._usable(ctx).values()]
            if len(tasks) > 1:
                state.metadata['research_status'] = [{'question': item['task'].question, 'status': item['status']} for item in tasks.values()]
            state.metadata['evidence_queries'] = [query for research in usable for query in
                [research['state'].user_message, *research['state'].metadata.get('evidence_queries', [])]]
            # The best passages of every part come first, so no part is crowded out.
            rows = zip_longest(*(self.researcher._ordered(research) for research in usable))
            documents = {doc.document_id: doc for row in rows for doc in row if doc}
            sources = {item['task'].source for item in tasks.values()}
            build_evidence(state, list(documents.values()), 'both' if len(sources) == 2 else sources.pop())
            if not state.selected_documents:
                state.metadata['answer_failure'] = 'no_evidence'
                return ctx | {'target': 'end'}
        await self.writer.run(state, ctx['budget'])
        self._event(state, 'Writer', 'Evaluator', 'Candidate answer written from the evidence.')
        return ctx | {'target': 'evaluate'}

    async def _evaluate(self, ctx):
        state, budget, tasks = ctx['state'], ctx['budget'], ctx['tasks']
        report_progress('verification', 'Checking the answer sentence by sentence…')
        state.metadata.pop('collaboration_request', None)
        ctx['target'] = 'end'
        review = None
        while review is None:
            try:
                review = await self.evaluator.run(state, budget, {number: item['task'].question for number, item in tasks.items()})
            except ValueError as exc:
                self._rejected(state, self.evaluator.name, exc)
                if ctx['corrected'] or not budget.remaining:
                    state.metadata['answer_failure'] = 'agent_review_rejected'
                    return ctx
                ctx['corrected'] = True  # A retried review uses the same single extra attempt as a correction.
        result = state.evaluation['answer_review'] = {'supported': len(review.supported), 'unsupported': len(review.unsupported), 'removed': 0}
        state.record_result(AgentResult(agent=self.evaluator.name, output=review.feedback or 'Every sentence is supported.', metadata=review.model_dump()))
        if review.complete and not review.unsupported:
            self._event(state, 'Evaluator', 'Local checks', f'{len(review.supported)} sentence(s) supported by the evidence.')
            return ctx
        feedback = review.feedback or 'Fix the unsupported sentences and cover the whole goal.'
        if review.research_task in tasks and self._follow_up(ctx, [review.research_task], {review.research_task: feedback}, 'Evaluator'):
            # New evidence renumbers the sources, so the old draft must not be revised.
            state.draft_answer = None
            return ctx
        body, spans = split_sentences(state.draft_answer)
        if not ctx['corrected'] and budget.remaining >= FINISH:
            ctx['corrected'] = True
            wrong = [body[slice(*spans[number - 1])] for number in review.unsupported]
            state.metadata['collaboration_request'] = feedback + (' Correct or remove: ' + ' | '.join(wrong) if wrong else '')
            self._event(state, 'Evaluator', 'Writer', feedback)
            report_progress('correction', 'A writing correction was requested…')
            ctx['target'] = 'write'
            return ctx
        if not review.complete:
            state.metadata['answer_failure'] = 'insufficient_evidence'
        elif not any(re.search(r'\[\d', body[slice(*spans[number - 1])]) for number in review.supported):
            state.metadata['answer_failure'] = 'agent_review_rejected'
        else:
            # Last resort: publish only what the evaluator accepted, and say so.
            for number in sorted(review.unsupported, reverse=True):
                start, end = spans[number - 1]
                body = body[:start] + body[end:].lstrip(' ')
            result['removed'] = len(review.unsupported)
            sources = state.draft_answer.split('\n\nSources:', 1)[1]
            state.draft_answer = state.rag_output = (f'{body.strip()}\n\nNote: {len(review.unsupported)} statement(s) removed because '
                                                     f'the evidence did not support them.\n\nSources:{sources}')
        self._event(state, 'Evaluator', 'Local checks', f"{result['removed']} unsupported sentence(s) removed." if result['removed'] else feedback)
        return ctx

    async def run(self, state):
        budget = AgentBudget(self.llm, state, settings.team_max_llm_calls)
        ctx = TeamState(state=state, budget=budget, started=time.perf_counter(), tasks={}, pending=[], follow_ups=0,
                        corrected=False, target='plan')
        try:
            if not self.researcher._sources(state):
                state.metadata['answer_failure'] = 'web_search_unconfigured'
                return
            await run_bounded(state, self.graph.ainvoke(ctx, {'recursion_limit': 40}))
        finally:
            state.evaluation.update(llm_calls=budget.calls, llm_call_budget=budget.limit)
            state.evaluation['team'] = {'tasks': [
                {'question': item['task'].question, 'source': item['task'].source, 'status': item['status'],
                 'passages': len(item['research']['ledger'])} for item in ctx['tasks'].values()]}
            state.plan = ['plan', 'research', 'judge', 'write', 'evaluate']
