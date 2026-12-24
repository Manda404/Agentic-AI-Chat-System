export type ModelCall = { agent: string; start: number; ms: number; tokens_in: number; tokens_out: number; ok: boolean };
export type Step = { agent: string; calls: number; ms: number; tokens: number; ok: boolean };

/** Group the calls of one question into columns read left to right; parallel researchers share a column. */
export function buildFlow(calls: ModelCall[]): Step[][] {
  const columns: Step[][] = [];
  for (const call of calls) {
    const last = columns[columns.length - 1];
    const same = last?.find((step) => step.agent === call.agent);
    if (same) {
      same.calls += 1;
      same.ms += call.ms;
      same.tokens += call.tokens_in + call.tokens_out;
      same.ok &&= call.ok;
      continue;
    }
    const step = { agent: call.agent, calls: 1, ms: call.ms, tokens: call.tokens_in + call.tokens_out, ok: call.ok };
    if (last && call.agent.startsWith("researcher_") && last[0].agent.startsWith("researcher_")) last.push(step);
    else columns.push([step]);
  }
  for (const column of columns) column.sort((a, b) => a.agent.localeCompare(b.agent));
  return columns;
}

export function seconds(ms: number | null): string {
  if (ms === null) return "--";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}
