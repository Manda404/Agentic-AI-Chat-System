"""Local evidence selection policy: hygiene and provenance, not factual truth."""
import re
from urllib.parse import urlsplit



class EvidencePreparation:
    """Remove unusable/repeated excerpts while retaining provenance diagnostics.

    Runs only on already authorized results. It cannot grant access, fetch URLs,
    decide which source is true, or interpret dates as document freshness.
    """

    def run(self, state, documents):
        retained, excluded, warnings, seen = [], [], [], {}
        for item in documents:
            text = re.sub(r'\s+', ' ', item.snippet).strip()
            if not text:
                excluded.append({'document_id': item.document_id, 'reason': 'empty_excerpt'})
                continue
            # Exact normalized text only: different numbers or qualifiers survive.
            if text in seen:
                excluded.append({'document_id': item.document_id, 'reason': 'duplicate_excerpt',
                                 'same_excerpt_as': seen[text]})
                continue
            seen[text] = item.document_id
            retained.append(item)
            if (item.document_id or '').startswith('web:'):
                try:
                    url = urlsplit(item.source)
                    valid = url.scheme in {'http', 'https'} and bool(url.hostname)
                except ValueError:
                    valid = False
                if not valid:
                    warnings.append({'document_id': item.document_id, 'reason': 'web_origin_unverified'})
            elif not (item.file_name or item.source).strip():
                warnings.append({'document_id': item.document_id, 'reason': 'missing_origin'})
        report = {'execution': 'local', 'llm_calls': 0, 'input_count': len(documents),
                  'retained_count': len(retained), 'excluded': excluded, 'warnings': warnings,
                  'decision': 'use_evidence' if retained else 'seek_evidence',
                  'factuality_evaluated': False}
        state.evaluation['evidence_audit'] = report
        return retained
