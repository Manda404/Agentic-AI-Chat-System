"""One hard call counter shared by all roles of a request."""
from app.services.llm_service import ModelCapability


class AgentBudgetExceeded(RuntimeError):
    pass


class AgentBudget:
    def __init__(self, llm, state, limit):
        self.llm, self.state, self.limit = llm, state, limit
        self.calls = 0

    @property
    def remaining(self):
        return self.limit - self.calls

    async def generate(self, prompt, role, max_tokens=768):
        if self.remaining <= 0:
            raise AgentBudgetExceeded('agent_budget_exhausted')
        self.calls += 1
        self.state.evaluation['llm_calls'] = self.calls
        counts = self.state.evaluation.setdefault('calls_by_role', {})
        counts[role] = counts.get(role, 0) + 1
        return await self.llm.generate(prompt=prompt, capability=ModelCapability.QUESTION_ANSWERING,
                                       temperature=0.0, max_tokens=max_tokens)
