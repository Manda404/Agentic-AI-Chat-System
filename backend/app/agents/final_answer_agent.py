"""Publish a validated draft or explicit abstention without regeneration."""
from app.models.chat_models import AgentResult
from app.state import GraphState


class FinalAnswerAgent:
    async def run(self, state: GraphState) -> AgentResult:
        if state.critic_passed:
            state.final_answer = state.draft_answer or ''
            status = 'clarification_requested' if state.metadata.get('clarification_requested') else 'answered'
        else:
            reason = state.metadata.get('answer_failure')
            if reason == 'citations_missing':
                state.final_answer = 'Sources were retrieved, but the generated answer did not cite them in its text. The answer was withheld because its source references could not be validated.'
            elif reason == 'citations_invalid':
                state.final_answer = 'Sources were retrieved, but the generated answer cited source numbers that were not supplied. The answer was withheld because its source references could not be validated.'
            elif reason == 'citations_unsupported':
                state.final_answer = 'Sources were retrieved, but the generated answer failed the configured lexical citation-support check. The answer was withheld; this check alone does not establish whether its claims are true or false.'
            elif reason == 'no_documents':
                state.final_answer = 'I could not find a usable passage in the indexed documents. Clarify your question or add a relevant document.'
            elif reason == 'insufficient_evidence':
                state.final_answer = 'I researched this question but did not find enough evidence to answer it reliably. Add a relevant document or try a more specific question.'
            elif reason == 'no_evidence':
                state.final_answer = 'The selected researchers could not collect usable evidence. Clarify the question or check the selected sources.'
            elif reason == 'web_search_unconfigured':
                state.final_answer = 'Web research is unavailable because Tavily is not configured on the backend.'
            elif reason == 'retrieval_unavailable':
                state.final_answer = 'Document search is unavailable. Please try again later.'
            elif reason == 'agent_timeout':
                state.final_answer = 'Research exceeded the time limit. Clarify your question or try again later.'
            elif reason == 'passage_unavailable':
                state.final_answer = 'A retrieved passage is no longer accessible. I cannot use its content as evidence.'
            elif reason == 'agent_budget_exhausted':
                state.final_answer = 'I could not establish a verifiable answer within the search budget. Could you clarify your question?'
            elif reason == 'invalid_agent_action':
                state.final_answer = 'The model did not produce a valid action. Please try again.'
            elif reason == 'llm_unavailable':
                state.final_answer = 'The generation service is unavailable. Please try again later.'
            elif reason == 'provider_daily_limit':
                state.final_answer = 'The daily API request limit has been reached. Remote calls are paused to protect your credits. The limit resets at midnight UTC.'
            elif reason == 'provider_budget_unavailable':
                state.final_answer = 'The API budget counter is unavailable. Remote calls are paused to protect your credits.'
            elif reason == 'llm_payment_required':
                state.final_answer = 'The model provider requires credits or a billing update before it can answer. Update the provider account or configure another model provider.'
            elif reason == 'llm_credits_exhausted':
                state.final_answer = 'The model provider reports that your monthly credits are exhausted. Add credits to the provider account or configure another provider to resume answers. Your indexed documents are still available.'
            elif state.route in {'calculation', 'document_list'}:
                state.final_answer = state.draft_answer or 'This tool is temporarily unavailable.'
            else:
                state.final_answer = 'I cannot provide a verifiable answer from this evidence. Clarify your question or add a relevant document.'
            status = 'abstained'
        state.evaluation['answer'] = {'status': status, 'reason': state.metadata.get('answer_failure') or ('validation_failed' if status == 'abstained' else None)}
        return AgentResult(agent='final_answer', output=state.final_answer, metadata=state.evaluation['answer'])
