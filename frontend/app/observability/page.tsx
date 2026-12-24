"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, ArrowRight, CheckCircle2, RefreshCw, ShieldCheck, XCircle } from "lucide-react";
import { buildFlow, seconds, type ModelCall } from "./flow";
import css from "./observability.module.css";

const BACKEND_URL = process.env.NEXT_PUBLIC_BACKEND_URL ?? "http://127.0.0.1:8000";
const TOKEN_STORAGE_KEY = "agentic-rag-platform-token";

type Trace = {
  id: number; created_at: number; strategy: string; mode: string | null; route: string | null; status: string;
  reason: string | null; ms: number; calls: ModelCall[]; documents: number; web: number; removed: number;
};

type Report = {
  questions: number; p50_ms: number | null; p95_ms: number | null; calls_today: number; daily_call_limit: number;
  statuses: Record<string, number>; tokens_by_agent: Record<string, number>; traces: Trace[];
  checks: { citations_ok: number; citations_rejected: number; sentences_removed: number; secrets_masked: number };
};

const words = (value: string) => value.replaceAll("_", " ");

function Status({ value }: { value: string }) {
  const ok = value === "answered" || value === "clarification_requested";
  return <span className={css.status}>{ok ? <CheckCircle2 size={14} className={css.good} /> : <XCircle size={14} className={css.bad} />}{words(value)}</span>;
}

export default function ObservabilityPage() {
  const [hours, setHours] = useState(24);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    const token = window.localStorage.getItem(TOKEN_STORAGE_KEY);
    setLoading(true);
    setError("");
    try {
      if (!token) throw new Error("Sign in from the chat page first.");
      const response = await fetch(`${BACKEND_URL}/api/v1/observability?hours=${hours}`, { headers: { Authorization: `Bearer ${token}` }, signal });
      if (response.status === 401) throw new Error("Your session has expired. Sign in again from the chat page.");
      if (response.status === 403) throw new Error("This page is reserved for administrators.");
      if (!response.ok) throw new Error("The report is unavailable. Try again later.");
      setReport(await response.json());
    } catch (cause) {
      if (signal?.aborted) return;
      setReport(null);
      setError(cause instanceof TypeError ? "The backend cannot be reached." : (cause as Error).message);
    }
    setLoading(false);
  }, [hours]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const selected = report?.traces.find((trace) => trace.id === selectedId) ?? report?.traces[0];
  const tokens = Object.entries(report?.tokens_by_agent ?? {}).sort((a, b) => b[1] - a[1]);
  const largest = Math.max(1, ...tokens.map(([, count]) => count));
  const unanswered = (report?.statuses.abstained ?? 0) + (report?.statuses.error ?? 0);

  return (
    <main className={css.page}>
      <div className={css.frame}>
        <header className={css.header}>
          <h1>Observability</h1>
          <div className={css.headerActions}>
            <Link href="/" className={css.control}><ArrowLeft size={14} /> Chat</Link>
            <select aria-label="Period" className={css.control} value={hours} onChange={(event) => setHours(Number(event.target.value))}>
              <option value={24}>Last 24 hours</option>
              <option value={168}>Last 7 days</option>
              <option value={720}>Last 30 days</option>
            </select>
            <button type="button" className={css.control} disabled={loading} onClick={() => void load()}><RefreshCw size={14} /> Refresh</button>
          </div>
        </header>

        {error ? <p role="alert" className={css.panel}>{error}</p> : null}
        {loading && !report ? <p role="status" className={css.panel}>Loading the report…</p> : null}

        {report ? (
          <>
            <section className={css.tiles} aria-label="Summary">
              {[
                ["Questions", String(report.questions)],
                ["Typical duration (p50)", seconds(report.p50_ms)],
                ["Slowest 5% (p95)", seconds(report.p95_ms)],
                ["Model calls today (UTC)", `${report.calls_today} / ${report.daily_call_limit}`],
                ["Not answered", String(unanswered)],
              ].map(([label, value]) => <div key={label} className={`${css.panel} ${css.tile}`}><span>{label}</span><strong>{value}</strong></div>)}
            </section>

            {selected ? (
              <>
                <section className={css.panel}>
                  <h2>Agent path — {words(selected.strategy)}, {new Date(selected.created_at * 1000).toLocaleString()}</h2>
                  {selected.calls.length ? (
                      <ol className={css.flow}>
                        {buildFlow(selected.calls).map((column, index) => (
                          <li key={index} className={css.column}>
                            {index ? <ArrowRight size={16} aria-hidden /> : null}
                            <div className={css.steps}>
                              {column.map((step) => (
                                <div key={step.agent} className={css.step}>
                                  <strong>{step.ok ? <CheckCircle2 size={14} className={css.good} aria-label="succeeded" /> : <XCircle size={14} className={css.bad} aria-label="failed" />}{words(step.agent)}</strong>
                                  <div>{seconds(step.ms)} · {step.calls} call{step.calls > 1 ? "s" : ""}</div>
                                  <div className={css.muted}>{step.tokens.toLocaleString()} tokens</div>
                                </div>
                              ))}
                            </div>
                          </li>
                        ))}
                      </ol>
                  ) : <p>This question used no model call.</p>}
                  <p className={css.muted}>
                    <Status value={selected.status} />{selected.reason ? ` — ${words(selected.reason)}` : ""} · {selected.documents} document and {selected.web} web passages given to the writer
                    {selected.removed ? ` · ${selected.removed} unsupported sentence(s) removed` : ""}
                  </p>
                </section>

                <div className={css.split}>
                  <section className={css.panel}>
                    <h2>Tokens by agent</h2>
                    {tokens.some(([, count]) => count) ? (
                      <dl className={css.bars}>
                        {tokens.map(([agent, count]) => (
                          <div key={agent} style={{ display: "contents" }} title={`${words(agent)}: ${count.toLocaleString()} tokens`}>
                            <dt>{words(agent)}</dt>
                            <dd><div className={css.bar} style={{ width: `${(count / largest) * 100}%` }} /></dd>
                            <dd className={css.muted}>{count.toLocaleString()}</dd>
                          </div>
                        ))}
                      </dl>
                    ) : <p>The provider reported no token usage.</p>}
                  </section>
                  <section className={css.panel}>
                    <h2>Answer checks</h2>
                    <ul className={css.checks}>
                      <li><CheckCircle2 size={14} className={css.good} /> Citations accepted <strong>{report.checks.citations_ok}</strong></li>
                      <li><XCircle size={14} className={css.bad} /> Citations missing or invalid <strong>{report.checks.citations_rejected}</strong></li>
                      <li><ShieldCheck size={14} /> Unsupported sentences removed <strong>{report.checks.sentences_removed}</strong></li>
                      <li><ShieldCheck size={14} /> Answers with a masked secret <strong>{report.checks.secrets_masked}</strong></li>
                    </ul>
                  </section>
                </div>

                <section className={css.panel}>
                  <h2>Latest questions</h2>
                  <div className={css.scroll} tabIndex={0} role="region" aria-label="Latest questions">
                    <table className={css.table}>
                      <thead><tr><th>Time</th><th>Strategy</th><th>Source mode</th><th className={css.number}>Calls</th><th className={css.number}>Tokens</th><th className={css.number}>Duration</th><th>Result</th></tr></thead>
                      <tbody>
                        {report.traces.map((trace) => (
                          <tr key={trace.id} className={css.row} data-selected={trace.id === selected.id}>
                            <td><button type="button" aria-pressed={trace.id === selected.id} onClick={() => setSelectedId(trace.id)}>{new Date(trace.created_at * 1000).toLocaleString()}</button></td>
                            <td>{trace.strategy}</td>
                            <td>{trace.mode ?? "--"}</td>
                            <td className={css.number}>{trace.calls.length}</td>
                            <td className={css.number}>{trace.calls.reduce((sum, call) => sum + call.tokens_in + call.tokens_out, 0).toLocaleString()}</td>
                            <td className={css.number}>{seconds(trace.ms)}</td>
                            <td><Status value={trace.status} />{trace.reason ? ` — ${words(trace.reason)}` : ""}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              </>
            ) : <p className={css.panel}>No question in this period. Ask one in the chat, then refresh.</p>}
            <p className={css.muted}>Questions, answers and document names are never stored here. History is kept for 30 days.</p>
          </>
        ) : null}
      </div>
    </main>
  );
}
