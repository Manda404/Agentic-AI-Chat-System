import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../app/chat-stream.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
});
const { readChatStream } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`);
const encoder = new TextEncoder();
function stream(text, bytewise = false) {
  const bytes = encoder.encode(text);
  return new ReadableStream({ start(controller) {
    if (bytewise) for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
    else controller.enqueue(bytes);
    controller.close();
  } });
}

test('handles fragmented UTF-8, heartbeat and multiple events', async () => {
  for (const bytewise of [false, true]) {
    const progress = [];
    const result = await readChatStream(stream(
      ': heartbeat\n\nevent: progress\ndata: {"stage":"research","message":"Recherche… été"}\n\n' +
      'event: result\ndata: {"answer":"Réponse"}\n\n', bytewise), event => progress.push(event));
    assert.deepEqual(result, { answer: 'Réponse' });
    assert.equal(progress[0].message, 'Recherche… été');
  }
});

test('delivers progress while the answer is still pending', async () => {
  let controller;
  let notify;
  const arrived = new Promise(resolve => { notify = resolve; });
  const body = new ReadableStream({ start(value) { controller = value; } });
  const result = readChatStream(body, notify);
  controller.enqueue(encoder.encode('event: progress\ndata: {"stage":"drafting","message":"Drafting…"}\n\n'));
  assert.equal((await arrived).stage, 'drafting');
  controller.enqueue(encoder.encode('event: result\ndata: {"answer":"Done"}\n\n'));
  assert.equal((await result).answer, 'Done');
});

test('reports server errors and premature disconnects', async () => {
  await assert.rejects(readChatStream(stream('event: error\ndata: {"message":"Unavailable"}\n\n'), () => {}), /Unavailable/);
  await assert.rejects(readChatStream(stream(': heartbeat\n\n'), () => {}), /connection ended/);
});
