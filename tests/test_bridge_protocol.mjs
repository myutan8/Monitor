import test from 'node:test';
import assert from 'node:assert/strict';
import { BridgeLineReader } from '../plugin/scripts/monitor-view/bridge-protocol.mjs';

test('nonce and request in one TCP chunk yield two frames', () => {
  const reader = new BridgeLineReader();
  const a = 'a'.repeat(32);
  const lines = reader.push(Buffer.from(`${a}\n${'b'.repeat(64)}{"action":"inspect"}\n`));
  assert.equal(reader.failed, false);
  assert.deepEqual(lines.map((x) => x.toString('utf8')), [a, `${'b'.repeat(64)}{"action":"inspect"}`]);
});

test('a frame split across chunks is preserved', () => {
  const reader = new BridgeLineReader();
  assert.deepEqual(reader.push(Buffer.from('a'.repeat(16))), []);
  assert.equal(reader.failed, false);
  const lines = reader.push(Buffer.from('a'.repeat(16) + '\r\nnext\n'));
  assert.deepEqual(lines.map((x) => x.toString('utf8')), ['a'.repeat(32), 'next']);
});

test('rejects oversized frames and buffer overflows', () => {
  const frameReader = new BridgeLineReader(1024, 32);
  assert.deepEqual(frameReader.push(Buffer.from('x'.repeat(40))), []);
  assert.equal(frameReader.failed, true);
  const bufferReader = new BridgeLineReader(64, 64);
  assert.deepEqual(bufferReader.push(Buffer.from('x'.repeat(65))), []);
  assert.equal(bufferReader.failed, true);
});

test('keeps a final incomplete frame and returns it after the newline arrives', () => {
  const reader = new BridgeLineReader();
  assert.deepEqual(reader.push(Buffer.from('one\ntwo')).map((x) => x.toString()), ['one']);
  assert.deepEqual(reader.push(Buffer.from('\n')).map((x) => x.toString()), ['two']);
});
