import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../app/observability/flow.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
});
const { buildFlow, seconds } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
const call = (agent, ok = true) => ({ agent, start: 0, ms: 100, tokens_in: 10, tokens_out: 1, ok });

test('parallel researchers share a column and a second round stays separate', () => {
  const flow = buildFlow(['research_lead', 'researcher_2', 'researcher_1', 'researcher_2', 'evidence_judge', 'researcher_2', 'writer_agent'].map((name) => call(name)));
  assert.deepEqual(flow.map((column) => column.map((step) => `${step.agent} x${step.calls}`)),
    [['research_lead x1'], ['researcher_1 x1', 'researcher_2 x2'], ['evidence_judge x1'], ['researcher_2 x1'], ['writer_agent x1']]);
  assert.equal(flow[1][1].tokens, 22);
});

test('one failed call marks the step, and empty traces are accepted', () => {
  assert.equal(buildFlow([call('autonomous_agent'), call('autonomous_agent', false)])[0][0].ok, false);
  assert.deepEqual(buildFlow([]), []);
  assert.deepEqual([seconds(null), seconds(420), seconds(12345)], ['--', '420 ms', '12.3 s']);
});
