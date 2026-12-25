"""Public web evidence researcher, with no document or history access."""
from app.agents.evidence_research_agent import EvidenceResearchAgent


class WebResearchAgent(EvidenceResearchAgent):
    domain = 'web'
    name = 'web_research_agent'
