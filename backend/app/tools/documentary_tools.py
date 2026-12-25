"""Read-only document and web tools; access scope is supplied by the server."""
from app.state import GraphState
from app.services.tavily_service import TavilyService
import re


class DocumentaryTools:
    def __init__(self, retrieval, search_service):
        self.web_service = TavilyService()
        self.retrieval = retrieval
        self.search_service = search_service

    async def rechercher(self, query: str, owner_id: str | None, conversation_id: str):
        # Fresh state per search avoids carrying over previous errors or selections.
        state = GraphState(conversation_id=conversation_id, user_message=query,
                           metadata={'user_id': owner_id, 'retrieval_query': query})
        await self.retrieval.run(state)
        if state.retrieval_metrics.get('search_error') and state.retrieval_metrics.get('vector_error'):
            raise RuntimeError('retrieval_unavailable')
        compressor = self.retrieval.compressor
        terms = compressor._terms(query)
        documents = [item.model_copy(update={
            'snippet': compressor._select_evidence(item.snippet, terms, 500), 'embedding': None,
        }) for item in state.selected_documents if item.document_id]
        return documents, state.retrieval_metrics

    async def lire_passage(self, passage_id: str, owner_id: str | None, allowed_ids: set[str]):
        if passage_id not in allowed_ids:
            raise ValueError('passage_not_discovered')
        # Reapply access filters: permissions may have changed since retrieval.
        document = await self.search_service.get_passage(passage_id, owner_id=owner_id)
        if document is None:
            raise PermissionError('passage_unavailable')
        return document

    @property
    def web_available(self):
        return self.web_service.available

    async def rechercher_web(self, query, *, time_range=None):
        return await self.web_service.search(query, time_range=time_range)

    async def comparer_passages(self, passage_ids, owner_id, discovered):
        """Compare two discovered excerpts; recheck document access before reads.

        Web excerpts use the request snapshot, never an arbitrary URL fetch.
        Differences are observations, not a semantic contradiction verdict.
        """
        if len(passage_ids) != 2 or len(set(passage_ids)) != 2 or any(key not in discovered for key in passage_ids):
            raise ValueError('Two distinct discovered passage IDs are required.')
        documents = []
        for key in passage_ids:
            item = discovered[key] if key.startswith('web:') else await self.lire_passage(key, owner_id, set(discovered))
            if item.document_id != key:
                raise PermissionError('passage_unavailable')
            documents.append(item.model_copy(update={'embedding': None}))
        values = [set(re.findall(r'\b\d+(?:[.,]\d+)?\b', item.snippet)) for item in documents]
        return documents, {'passage_ids': passage_ids,
                           'identical_text': documents[0].snippet.strip() == documents[1].snippet.strip(),
                           'numbers_only_in_first': sorted(values[0] - values[1])[:20],
                           'numbers_only_in_second': sorted(values[1] - values[0])[:20],
                           'semantic_contradiction_evaluated': False}
