"""Document-only researcher; returns evidence to WriterAgent."""
from app.agents.evidence_research_agent import EvidenceResearchAgent


class DocumentaryResearchAgent(EvidenceResearchAgent):
    domain = 'documents'
    name = 'documentary_research_agent'
