import test from 'node:test';
import assert from 'node:assert/strict';
import { project } from '../plugin/scripts/monitor-view/sync.mjs';

function sessionWithEnd(reason) {
  return {
    snapshotEvents: () => [
      { type: 'user/message', seq: 1, time: 1, data: { source: { kind: 'user' }, content: [{ type: 'text', text: 'hello' }] } },
      { type: 'assistant/message', seq: 2, time: 2, data: { message: { content: [{ type: 'text', text: 'world' }] } } },
      { type: 'turn/end', seq: 3, time: 3, data: { reason } },
    ],
  };
}

test('projects completed, aborted and failed turn-end reasons distinctly', () => {
  assert.equal(project(sessionWithEnd({ kind: 'completed' }))[0].status, 'completed');
  assert.equal(project(sessionWithEnd({ kind: 'aborted' }))[0].status, 'aborted');
  assert.equal(project(sessionWithEnd({ kind: 'cancelled' }))[0].status, 'aborted');
  assert.equal(project(sessionWithEnd({ kind: 'error' }))[0].status, 'failed');
});

test('keeps user-visible prompt and reply text only', () => {
  const turns = project(sessionWithEnd({ kind: 'completed' }));
  assert.equal(turns.length, 1);
  assert.equal(turns[0].prompt, 'hello');
  assert.equal(turns[0].reply, 'world');
});
