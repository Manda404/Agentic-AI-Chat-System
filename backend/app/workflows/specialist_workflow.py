"""Source-specific evidence workers, one writer and optional independent review."""
import asyncio
import json
from typing import TypedDict

from langgraph.graph import START, END, StateGraph

from app.agents.context_compression_agent import ContextCompressionAgent
from app.agents.documentary_research_agent import DocumentaryResearchAgent
from app.agents.web_research_agent import WebResearchAgent
from app.agents.writer_agent import WriterAgent
from app.agents.source_planning_agent import SourcePlanningAgent
from app.agents.evidence_verification_agent import EvidenceVerificationAgent
from app.config.settings import settings
from app.services.agent_budget import AgentBudget, AgentBudgetExceeded
from app.services.llm_service import generation_failure_reason
from app.services.progress import report_progress
from app.services.evidence_preparation import EvidencePreparation


class SpecialistState(TypedDict):
    state: object
    budget: object
    plan: object
    documents: list
    web: list
    target: str
    corrections: int


def build_evidence(state, documents, sources):
    """Bound the ordered evidence and store exactly what the writer sees and may cite."""
    excerpts = ContextCompressionAgent(None)
    docs = EvidencePreparation().run(state, documents)[:settings.max_rag_documents]
    payload, retained = [], []
    per_doc = max(0, settings.max_rag_context_chars // max(1, len(docs)) - 350)
    # A full passage from read/compare is reduced around the question and the queries that found it.
    terms = excerpts._terms(' '.join([state.user_message, *state.metadata.get('evidence_queries', [])]))
    for doc in docs:
        item = {'label': len(payload) + 1, 'kind': 'web' if doc.document_id.startswith('web:') else 'document',
                'id': doc.document_id, 'title': doc.title[:100], 'source': (doc.file_name or doc.source)[:200],
                'text': excerpts._select_evidence(doc.snippet, terms, per_doc)}
        if not item['text'].strip() or len(json.dumps(payload + [item], ensure_ascii=False)) > settings.max_rag_context_chars:
            continue
        payload.append(item)
        retained.append(doc.model_copy(update={'snippet': item['text'], 'embedding': None}))
    state.search_results = state.reranked_results = retained
    state.metadata['context_document_count'] = len(retained)
    state.compressed_context = json.dumps(payload, ensure_ascii=False)
    state.evaluation['source_status'] = {kind: ('not_requested' if kind not in
        ({'documents', 'web'} if sources == 'both' else {sources}) else
        'available' if any(item['kind'] == ('document' if kind == 'documents' else 'web') for item in payload) else 'unavailable_or_empty')
        for kind in ('documents', 'web')}


class SpecialistWorkflow:
    def __init__(self, llm, tools):
        self.llm, self.tools = llm, tools
        self.planner = SourcePlanningAgent()
        self.documentary = DocumentaryResearchAgent(tools)
        self.web = WebResearchAgent(tools)
        self.writer = WriterAgent()
        self.verifier = EvidenceVerificationAgent()
        graph = StateGraph(SpecialistState)
        handlers = {'planner': self._plan, 'documentary_research': self._documents,
                    'web_research': self._web, 'writer': self._write, 'verifier': self._verify}
        for name, handler in handlers.items():
            graph.add_node(name, handler)
        graph.add_edge(START, 'planner')
        for name in handlers:
            graph.add_conditional_edges(name, lambda ctx: ctx['target'], {**{k: k for k in handlers}, 'end': END})
        self.graph = graph.compile()

    def _event(self, state, sender, recipient, message):
        state.evaluation.setdefault('collaboration', []).append({'from': sender, 'to': recipient, 'message': message})

    async def _plan(self, ctx):
        report_progress('planning', 'Selecting document and web research…')
        plan = await self.planner.run(ctx['state'], ctx['budget'], settings.agent_llm_planning)
        ctx['plan'] = plan
        ctx['target'] = 'web_research' if plan.sources == 'web' else 'documentary_research'
        self._event(ctx['state'], 'Planner', 'Researchers', f'Selected sources: {plan.sources}')
        return ctx

    def _reserve(self):
        return 1 + int(settings.agent_llm_verification)

    async def _documents(self, ctx):
        # Reserve one web decision for mixed questions, plus writing/review.
        ctx['documents'] = await self.documentary.run(ctx['plan'].document_query, ctx['state'], ctx['budget'],
                                                    self._reserve() + int(ctx['plan'].sources == 'both'))
        ctx['target'] = 'web_research' if ctx['plan'].sources == 'both' else 'writer'
        self._event(ctx['state'], 'Document researcher', 'Writer', f"{len(ctx['documents'])} excerpts collected; no answer drafted.")
        return ctx

    async def _web(self, ctx):
        if self.tools.web_available:
            ctx['web'] = await self.web.run(ctx['plan'].web_query, ctx['state'], ctx['budget'], self._reserve())
        else:
            ctx['state'].evaluation['web_research_agent'] = {'error': 'web_search_unconfigured', 'llm_calls': 0, 'evidence_count': 0}
        ctx['target'] = 'writer'
        self._event(ctx['state'], 'Web researcher', 'Writer', f"{len(ctx['web'])} public excerpts collected; no answer drafted.")
        return ctx

    def _evidence(self, ctx):
        # Round-robin avoids starving either source type in mixed requests.
        merged = []
        for i in range(max(len(ctx['documents']), len(ctx['web']))):
            for group in (ctx['documents'], ctx['web']):
                if i < len(group):
                    merged.append(group[i])
        build_evidence(ctx['state'], merged, ctx['plan'].sources)

    async def _write(self, ctx):
        report_progress('drafting', 'Writing one answer from the collected evidence…')
        if not ctx['corrections']:
            self._evidence(ctx)
        if not ctx['state'].selected_documents:
            ctx['state'].metadata['answer_failure'] = ('web_search_unconfigured' if ctx['plan'].sources == 'web'
                and not self.tools.web_available else 'no_evidence')
            ctx['target'] = 'end'
            return ctx
        await self.writer.run(ctx['state'], ctx['budget'])
        ctx['target'] = 'verifier' if settings.agent_llm_verification else 'end'
        self._event(ctx['state'], 'Writer', 'Verifier' if settings.agent_llm_verification else 'Local checks', 'Final candidate written from evidence.')
        return ctx

    async def _verify(self, ctx):
        report_progress('verification', 'Reviewing the answer against evidence…')
        state = ctx['state']
        review = await self.verifier.run(state, ctx['budget'])
        ctx['target'] = 'end'
        if not review.approved:
            if review.next_step == 'revise' and not ctx['corrections'] and ctx['budget'].remaining >= 2:
                ctx['corrections'] = 1
                state.metadata['collaboration_request'] = review.feedback
                ctx['target'] = 'writer'
                report_progress('correction', 'One writing correction requested…')
            else:
                # Missing evidence is explicit; no uncontrolled research restart.
                state.metadata['answer_failure'] = 'insufficient_evidence' if review.next_step == 'research' else 'agent_review_rejected'
        self._event(state, 'Verifier', 'Writer' if ctx['target'] == 'writer' else 'Local checks', review.feedback)
        return ctx

    async def run(self, state):
        state.evaluation['architecture'] = 'specialist'
        budget = AgentBudget(self.llm, state, settings.agent_max_llm_calls)
        ctx = SpecialistState(state=state, budget=budget, plan=None, documents=[], web=[], target='planner', corrections=0)
        try:
            async with asyncio.timeout(settings.documentary_agent_timeout_seconds):
                await self.graph.ainvoke(ctx)
        except TimeoutError:
            state.metadata['answer_failure'] = 'agent_timeout'
        except AgentBudgetExceeded:
            state.metadata['answer_failure'] = 'agent_budget_exhausted'
        except (ValueError, TypeError):
            state.metadata['answer_failure'] = 'invalid_agent_action'
        except Exception as exc:
            state.metadata.setdefault('answer_failure', generation_failure_reason(exc))
        finally:
            state.evaluation['llm_calls'] = budget.calls
            state.evaluation['llm_call_budget'] = budget.limit
            state.evaluation['specialist_workflow'] = {'llm_calls': budget.calls, 'llm_call_budget': budget.limit,
                'planning': settings.agent_llm_planning, 'verification': settings.agent_llm_verification}
            state.plan = ['source planning', 'selected evidence researchers', 'writer', 'optional verifier', 'local checks']
