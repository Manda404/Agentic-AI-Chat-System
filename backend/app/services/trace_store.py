"""One local line per question for the observability page: timings, tokens and outcomes.

Never stores questions, answers, passages, document names, users or conversation identifiers.
"""
import json
import sqlite3
import time
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path

from app.config.settings import settings
from app.logger import logger

RETENTION_DAYS = 30
RECENT = 50

# Request-local, like progress_sink. A label (one numbered researcher) wins over a role.
model_calls: ContextVar[list | None] = ContextVar('model_calls', default=None)
agent_role: ContextVar[str] = ContextVar('agent_role', default='answer')
agent_label: ContextVar[str | None] = ContextVar('agent_label', default=None)


def record_model_call(started, usage, ok):
    calls = model_calls.get()
    if calls is not None:
        calls.append({'agent': agent_label.get() or agent_role.get(), 'start': started, 'ms': round((time.perf_counter() - started) * 1000),
                      'tokens_in': getattr(usage, 'prompt_tokens', None) or 0, 'tokens_out': getattr(usage, 'completion_tokens', None) or 0, 'ok': ok})


def build_trace(state, strategy, started, calls):
    evaluation = state.evaluation
    answer = evaluation.get('answer') or {'status': 'error', 'reason': None}  # The graph stopped before its last step.
    citations = evaluation.get('citation_validation') or {}
    documents = state.selected_documents if state.route == 'rag' else []
    web = sum((doc.document_id or '').startswith('web:') for doc in documents)
    return {'strategy': strategy, 'mode': state.metadata.get('request_mode'), 'route': state.route,
            'status': answer['status'], 'reason': answer['reason'], 'ms': round((time.perf_counter() - started) * 1000),
            'calls': [{**call, 'start': round((call['start'] - started) * 1000)} for call in sorted(calls, key=lambda call: call['start'])],
            'documents': len(documents) - web, 'web': web,
            'citations_ok': None if not citations or citations.get('skipped') else citations['passed'],
            'removed': evaluation.get('answer_review', {}).get('removed', 0),
            'redacted': bool(evaluation.get('safety', {}).get('redacted'))}


def percentile(values, share):
    return sorted(values)[max(0, -(-len(values) * share // 100) - 1)] if values else None


def build_timeline(traces, now, hours):
    """Typical and slowest durations per hour, six hours or day. Periods without a question are left out, not set to zero."""
    size = 3600 if hours <= 24 else 6 * 3600 if hours <= 168 else 86400
    buckets = {}
    for trace in traces:
        buckets.setdefault(trace['created_at'] // size * size, []).append(trace['ms'])
    return {'from': (now - hours * 3600) // size * size, 'to': now // size * size + size, 'bucket_seconds': size,
            'points': [{'start': start, 'questions': len(values), 'p50_ms': percentile(values, 50), 'p95_ms': percentile(values, 95)}
                       for start, values in sorted(buckets.items())]}


class TraceStore:
    # shortcut: local file, lost on redeploy without a persistent disk; move to MongoDB if the history must survive.
    def __init__(self, path=None):
        self.path = Path(path or Path(settings.provider_budget_path).with_name('traces.sqlite3'))

    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute('CREATE TABLE IF NOT EXISTS traces (id INTEGER PRIMARY KEY, created_at INTEGER NOT NULL, data TEXT NOT NULL)')
        return db

    def save(self, trace):
        """Observability must never break an answer."""
        try:
            with closing(self._connect()) as db, db:
                now = int(time.time())
                db.execute('DELETE FROM traces WHERE created_at < ?', (now - RETENTION_DAYS * 86400,))
                db.execute('INSERT INTO traces (created_at, data) VALUES (?, ?)', (now, json.dumps(trace)))
        except (OSError, sqlite3.Error) as exc:
            logger.bind(error_type=type(exc).__name__).warning('Trace not saved.')

    def report(self, hours):
        now = int(time.time())
        with closing(self._connect()) as db:
            rows = db.execute('SELECT id, created_at, data FROM traces WHERE created_at >= ? ORDER BY id DESC',
                              (now - hours * 3600,)).fetchall()
        traces = [{'id': key, 'created_at': created, **json.loads(data)} for key, created, data in rows]
        tokens, statuses = {}, {}
        for trace in traces:
            statuses[trace['status']] = statuses.get(trace['status'], 0) + 1
            for call in trace['calls']:
                # Numbered researchers are one role in the totals.
                role = 'researcher' if call['agent'].startswith('researcher') else call['agent']
                tokens[role] = tokens.get(role, 0) + call['tokens_in'] + call['tokens_out']
        durations = [trace['ms'] for trace in traces]
        return {'questions': len(traces), 'p50_ms': percentile(durations, 50), 'p95_ms': percentile(durations, 95),
                'statuses': statuses, 'tokens_by_agent': tokens,
                'checks': {'citations_ok': sum(trace['citations_ok'] is True for trace in traces),
                           'citations_rejected': sum(trace['citations_ok'] is False for trace in traces),
                           'sentences_removed': sum(trace['removed'] for trace in traces),
                           'secrets_masked': sum(trace['redacted'] for trace in traces)},
                'timeline': build_timeline(traces, now, hours), 'traces': traces[:RECENT]}
