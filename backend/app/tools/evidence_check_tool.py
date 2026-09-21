"""Local evidence checks for the verifier; no provider or network calls."""
import re

from app.models.chat_models import ToolResult
from app.tools.citation_validator_tool import CitationValidatorTool


class EvidenceCheckTool:
    def run(self, answer, documents):
        citations = CitationValidatorTool(require_support=False).run(answer, documents)
        body = answer.split('\n\nSources:', 1)[0]
        claims = []
        for sentence in re.split(r'(?<=[.!?])\s+|\n+', body):
            labels = sorted({int(n) for n in re.findall(r'\[(\d+)\]', sentence)})
            if not labels:
                continue
            text = re.sub(r'\[\d+\]', '', sentence)
            numbers = set(re.findall(r'\b\d+(?:[.,]\d+)?\b', text))
            excerpts = [documents[n - 1].snippet for n in labels if 1 <= n <= len(documents)]
            source_numbers = set(re.findall(r'\b\d+(?:[.,]\d+)?\b', ' '.join(excerpts)))
            claims.append({'text': text.strip()[:500], 'labels': labels,
                           'numbers_not_found': sorted(numbers - source_numbers)[:20]})
        return ToolResult(tool='evidence_check', success=True,
            output='Citation structure and numeric occurrences checked; semantic verification remains necessary.',
            metadata={'structurally_valid': citations.success,
                      'missing_citations': citations.metadata['missing_citations'],
                      'invalid_labels': citations.metadata['invalid_labels'],
                      'claims': claims[:12], 'truncated': len(claims) > 12,
                      'factuality_evaluated': False,
                      'limitations': 'Missing numbers are hints, not contradictions: calculations, written numbers and formats may differ.'})
