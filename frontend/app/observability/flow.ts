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

export type Timeline = {
  from: number; to: number; bucket_seconds: number;
  points: Array<{ start: number; questions: number; p50_ms: number; p95_ms: number }>;
};

/** Positions in percent of the plot. The line is only drawn between neighbouring periods, never across a gap. */
export function plotTimeline(timeline: Timeline) {
  const { from, to, bucket_seconds: size, points } = timeline;
  const highest = Math.max(1, ...points.map((point) => point.p50_ms));
  const power = 10 ** Math.floor(Math.log10(highest));
  const max = [1, 2, 5, 10].map((step) => step * power).find((value) => value >= highest) ?? highest;
  const dots = points.map((point) => ({ ...point, x: ((point.start + size / 2 - from) / (to - from)) * 100, y: 100 - (point.p50_ms / max) * 100 }));
  const path = dots.map((dot, index) => `${index && dot.start - dots[index - 1].start === size ? "L" : "M"}${dot.x} ${dot.y}`).join(" ");
  return { max, dots, path, width: (size / (to - from)) * 100 };
}
