import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

// Run the actual panel closure without booting a browser, timers or a real host.
// Keep rendering helpers that produce the text and event markup under test.
const html = readFileSync(new URL('../plugin/ui/app-template.html', import.meta.url), 'utf8');
const script = html.slice(html.indexOf('(() => {') + '(() => {'.length,
                          html.lastIndexOf('if (document.readyState'));
const createPanel = new Function('window', 'document', 'fetch', 'host', 'messages', script + `
  const noop = () => {};
  renderAll = renderFeed = renderChrome = renderSidebar = renderComposer = renderModelMenu = closeMenus = noop;
  saveGroupState = noop;
  ensureBridge = async () => {};
  callHostTool = host;
  toast = (message, error) => messages.push({message, error});
  return {state, loadState, loadContext, loadModels, selectConversation, selectSession,
          renderEvents, renderTurn, turnKeyOf, turnRenderSig, loadEarlierEvents, loadFullText,
          prunePanelCaches};
`);

function panel({ embedded = false, request = () => { throw Error('unexpected request'); } } = {}) {
  const classes = new Set();
  const app = { classList: { add: x => classes.add(x), remove: x => classes.delete(x) } };
  const messages = [];
  const win = {};
  win.parent = embedded ? {} : win;
  win.addEventListener = () => {};
  const doc = { addEventListener() {}, getElementById: () => app, querySelector: () => null };
  const fetch = async (url, options) => {
    const value = await request(new URL(url, 'http://localhost'), options);
    return { ok: true, json: async () => value };
  };
  const host = async (name, args) => ({ structuredContent: await request(name, args) });
  const api = createPanel(win, doc, fetch, host, messages);
  api.state.data = { sessions: [] };
  api.state.lastContextAt = Date.now();
  return { ...api, classes, messages };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

for (const embedded of [false, true]) {
  test(`stale failures cannot mark a successful newer poll offline (embedded=${embedded})`, async () => {
    const first = deferred();
    const replies = [first.promise, { changed: false, fingerprint: 'fresh' }];
    const p = panel({ embedded, request: () => {
      if (!replies.length) throw Error('new failure');
      return replies.shift();
    } });
    const old = p.loadState();
    await p.loadState();
    first.reject(Error('late failure'));
    await old;
    assert.equal(p.state.lastFingerprint, 'fresh');
    assert.equal(p.state.error, '');
    assert.equal(p.classes.has('offline-mode'), false);
    await p.loadState();
    assert.equal(p.state.error, 'new failure');
    assert.equal(p.classes.has('offline-mode'), true);
  });
}

function focus(p, sessionId, turn) {
  const sess = { session_id: sessionId, turns: [turn] };
  p.state.sessionId = sessionId;
  p.state.data = { sessions: [sess] };
  const key = p.turnKeyOf(turn, 0, sessionId);
  const dataset = { sessionId, turnKey: key, turnId: turn.turn_id || '', dispatchId: turn.dispatch_id || '' };
  return {
    key, dataset,
    history: before => p.loadEarlierEvents({ dataset: { ...dataset, before: String(before) } }),
    events: () => p.renderEvents(turn, key, sessionId),
  };
}

test('same turn ID in different sessions keeps history, cursors and expansion separate', async () => {
  const p = panel({ request: () => ({ events: [{ text: 'only A' }], start: 0, end: 1 }) });
  const turn = { turn_id: 'turn-1', omitted_events: 1, events: [] };
  const a = focus(p, 'A', turn);
  await a.history(1);
  p.state.openExec.add(a.key);
  p.state.openCmd.add(a.key + ':same-id');
  assert.match(a.events(), /only A/);
  assert.doesNotMatch(a.events(), /load-history/);

  const b = focus(p, 'B', { ...turn, omitted_events: 5, events: [
    { kind: 'command', cmd: 'version', call_id: 'same-id', output: 'closed B' },
  ] });
  assert.doesNotMatch(b.events(), /only A|closed B/);
  assert.match(b.events(), /data-before="5"/);
  assert.equal(p.state.openExec.has(b.key), false);
  assert.match(focus(p, 'A', turn).events(), /only A/);
});

test('dispatches, retries and fallback IDs cannot reuse another turn’s history', async () => {
  const p = panel({ request: () => ({ events: [{ text: 'first try' }], start: 0, end: 1 }) });
  const t = { turn_id: 'pending', dispatch_id: 'd1', omitted_events: 1, attempt_count: 1 };
  await focus(p, 'S', t).history(1);
  for (const extra of [{ dispatch_id: 'd2' }, { attempt_count: 2 }]) {
    const other = focus(p, 'S', { ...t, ...extra });
    assert.doesNotMatch(other.events(), /first try/);
    assert.match(other.events(), /data-before="1"/);
  }
  assert.notEqual(p.turnKeyOf({}, 0, 'S'), p.turnKeyOf({}, 0, 'T'));
  assert.notEqual(p.turnKeyOf({ turn_id: 'b:c' }, 0, 'a'), p.turnKeyOf({ turn_id: 'c' }, 0, 'a:b'));
});

test('a delayed history page does not open another session or post its toast', async () => {
  const page = deferred();
  const p = panel({ request: () => page.promise });
  const turn = { turn_id: 'turn-1', omitted_events: 1 };
  const pending = focus(p, 'A', turn).history(1);
  const other = focus(p, 'B', turn);
  page.resolve({ events: [{ text: 'late A' }], start: 0, end: 1 });
  await pending;
  assert.doesNotMatch(other.events(), /late A/);
  assert.equal(p.state.openExec.has(other.key), false);
  assert.deepEqual(p.messages, []);
});

test('history pages merge by absolute range when the current byte budget shifts', async () => {
  const replies = [
    { events: Array.from({ length: 60 }, (_, i) => ({ text: 'old-' + (i + 18) })), start: 18, end: 78 },
    { events: Array.from({ length: 60 }, (_, i) => ({ text: 'old-' + (i + 28) })), start: 28, end: 88 },
  ];
  const p = panel({ request: () => replies.shift() });
  const turn = { turn_id: 'turn-1', omitted_events: 78, events: Array.from({ length: 62 }, (_, i) => ({ text: 'tail-' + (i + 78) })) };
  const a = focus(p, 'S', turn);
  await a.history(78);
  const shiftedLater = { ...turn, omitted_events: 68, events: Array.from({ length: 72 }, (_, i) => ({ text: 'tail-' + (i + 68) })) };
  const shiftedEarlier = { ...turn, omitted_events: 88, events: Array.from({ length: 52 }, (_, i) => ({ text: 'tail-' + (i + 88) })) };
  const htmlLater = p.renderEvents(shiftedLater, a.key, 'S');
  const htmlEarlier = p.renderEvents(shiftedEarlier, a.key, 'S');
  const ids = html => [...html.matchAll(/(?:old|tail)-(\d+)/g)].map(m => Number(m[1]));
  assert.equal(new Set(ids(htmlLater)).size, ids(htmlLater).length);
  assert.equal(new Set(ids(htmlEarlier)).size, ids(htmlEarlier).length);
  assert.match(htmlEarlier, /data-before="88"/);
  p.state.data = { sessions: [{ session_id: 'S', turns: [shiftedEarlier] }] };
  await a.history(88);
  const complete = ids(p.renderEvents(shiftedEarlier, a.key, 'S')).sort((x, y) => x - y);
  assert.deepEqual(complete, Array.from({ length: 122 }, (_, i) => i + 18));
});

for (const embedded of [false, true]) {
  test(`history gaps stay reachable after reading through zero (embedded=${embedded})`, async () => {
    const records = (start, end) => Array.from({ length: end - start }, (_, i) => ({ text: 'record-' + (start + i) + '!' }));
    const p = panel({ embedded, request: (url, args) => {
      const end = embedded ? args.before : Number(url.searchParams.get('before'));
      const start = Math.max(0, end - 60);
      return { start, end, events: records(start, end) };
    } });
    const turn = { turn_id: 't', omitted_events: 60, events: records(60, 110) };
    const v = focus(p, 'S', turn);
    const checkComplete = count => {
      const html = v.events();
      assert.doesNotMatch(html, /load-history/);
      assert.deepEqual([...html.matchAll(/record-(\d+)!/g)].map(m => Number(m[1])),
                       Array.from({ length: count }, (_, i) => i));
    };
    await v.history(60);
    checkComplete(110);
    turn.omitted_events = 70;
    turn.events = records(70, 110);
    assert.equal(v.events().match(/data-before="(\d+)"/)?.[1], '70');
    assert.match(v.events(), /剩余 10 条/);
    await v.history(70);
    checkComplete(110);
    turn.omitted_events = 150;
    turn.events = records(150, 160);
    await v.history(150);
    assert.equal(v.events().match(/data-before="(\d+)"/)?.[1], '90');
    assert.match(v.events(), /剩余 20 条/);
    await v.history(90);
    checkComplete(160);
    const stored = p.state.historyPages.get(v.key);
    assert.equal(stored.reduce((n, page) => n + page.events.length, 0), 150);
  });
}

test('the visible window spans history and live events without changing command keys', async () => {
  const commands = (src, start, end) => Array.from({ length: end - start }, (_, i) => ({
    kind: 'command', cmd: src + (start + i), output: 'result-' + (start + i),
  }));
  const p = panel({ request: () => ({ start: 10, end: 20, events: commands('past-', 10, 20) }) });
  const turn = { turn_id: 't', omitted_events: 20, events: commands('live-', 20, 23) };
  const v = focus(p, 'S', turn);
  await v.history(20);
  turn.omitted_events = 18;
  turn.events = commands('live-', 18, 23);
  p.state.openCmd.add(v.key + ':17');
  p.state.eventLimit.set(v.key, 6);
  assert.deepEqual(v.events().match(/(?:past|live)-\d+/g),
                   ['past-17', 'live-18', 'live-19', 'live-20', 'live-21', 'live-22']);
  assert.match(v.events(), /result-17/);
  p.state.eventLimit.set(v.key, 2);
  assert.deepEqual(v.events().match(/(?:past|live)-\d+/g), ['live-21', 'live-22']);
  assert.doesNotMatch(v.events(), /result-17/);
});

test('inactive history and full-text caches are bounded by recent sessions', () => {
  const p = panel();
  for (let i = 0; i < 10; i++) {
    const sid = 'S' + i;
    const key = p.turnKeyOf({ turn_id: 'turn-1' }, 0, sid);
    p.state.cacheSessions.set(sid, i + 1);
    p.state.historyPages.set(key, [{ events: [{ text: sid }], start: 0, end: 1 }]);
    p.state.fullText.set(key + ':final_message', { revision: 'r', text: sid });
    p.state.eventLimit.set(key, 120);
    p.state.turnSig.set(key, sid);
    p.state.openExec.add(key);
    p.state.openCmd.add(key + ':cmd');
  }
  p.prunePanelCaches('S9');
  for (let i = 0; i < 10; i++) {
    const key = p.turnKeyOf({ turn_id: 'turn-1' }, 0, 'S' + i);
    const kept = i >= 4;
    assert.equal(p.state.historyPages.has(key), kept);
    assert.equal(p.state.fullText.has(key + ':final_message'), kept);
    assert.equal(p.state.openExec.has(key), kept);
  }
  assert.equal(p.state.historyPages.size, 6);
});

function loadText(p, turn, field = 'final_message') {
  const { dataset } = focus(p, 'S', turn);
  return p.loadFullText({ dataset: { ...dataset, textField: field, revision: turn[field + '_revision'] } });
}

test('prompt and reply caches validate their revisions independently, including unclipped text', async () => {
  const seen = [];
  const p = panel({ request: url => {
    const q = url.searchParams;
    seen.push([q.get('field'), q.get('revision'), q.get('start')]);
    if (q.get('field') === 'prompt') return { text: 'full question', next: null };
    return q.get('start') === '0' ? { text: 'old🚀', next: 4 } : { text: 'reply', next: null };
  } });
  const t = { turn_id: 'turn-1', prompt: 'short', prompt_revision: 'p1',
    final_message: 'preview', final_message_revision: 'v1' };
  const render = () => p.renderTurn(t, 0, 'S', {});
  await loadText(p, t, 'prompt');
  await loadText(p, t);
  assert.deepEqual(seen, [['prompt', 'p1', '0'], ['final_message', 'v1', '0'], ['final_message', 'v1', '4']]);
  assert.match(render(), /old🚀reply/);
  t.final_message = 'updated';
  t.final_message_revision = 'v2';
  assert.match(render(), /full question/);
  assert.match(render(), /updated/);
  assert.match(render(), /data-revision="v2"/);
  delete t.prompt_revision;
  t.prompt = 'new question';
  assert.match(render(), /new question/);
  assert.doesNotMatch(render(), /full question|old🚀reply/);
});

test('a late page cannot overwrite a newer reply or continue loading it', async () => {
  const old = deferred();
  let requests = 0;
  const p = panel({ embedded: true, request: (name, args) => {
    requests++;
    return args.revision === 'old' && !args.start ? old.promise : { text: args.revision, next: null };
  } });
  const t = { turn_id: 't', final_message_revision: 'old' };
  const first = loadText(p, t);
  await Promise.resolve();
  const updated = { ...t, final_message_revision: 'latest' };
  await loadText(p, updated);
  old.resolve({ text: 'obsolete', next: 8 });
  await first;
  assert.equal(requests, 2);
  assert.match(p.renderTurn(updated, 0, 'S', {}), /latest/);
  assert.equal(p.messages.length, 1);
});

test('truncated paging cannot masquerade as a complete reply and can be retried', async () => {
  let pages = 0;
  const p = panel({ request: () => ({ text: 'x', next: ++pages }) });
  const t = { turn_id: 't', final_message_revision: 'v1' };
  const { dataset } = focus(p, 'S', t);
  const button = { textContent: 'load', dataset: { ...dataset, textField: 'final_message', revision: 'v1' } };
  await p.loadFullText(button);
  assert.equal(pages, 300);
  assert.equal(p.messages.at(-1).error, true);
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, 'load');
  assert.match(p.renderTurn(t, 0, 'S', {}), /data-action="load-text"/);
});

for (const embedded of [false, true]) {
  test(`conversation context and model requests ignore a late previous conversation (embedded=${embedded})`, async () => {
    const contextA = deferred();
    const modelsA = deferred();
    const contextB = deferred();
    const modelsB = deferred();
    const p = panel({
      embedded,
      request: (target, args) => {
        const name = embedded ? target : new URL(target).pathname;
        const cid = embedded ? args.conversation_id : new URL(target).searchParams.get('conversation_id');
        if (name.includes('panel-context')) return cid === 'A' ? contextA.promise : contextB.promise;
        if (name.includes('models') || name === 'list_codex_models') return cid === 'A' ? modelsA.promise : modelsB.promise;
        return { changed: false, fingerprint: 'unused' };
      },
    });
    p.state.conversationId = 'A';
    const oldContext = embedded ? Promise.resolve() : p.loadContext();
    const oldModels = p.loadModels('codex');
    p.state.conversationId = 'B';
    const newContext = embedded ? Promise.resolve() : p.loadContext();
    const newModels = p.loadModels('codex');
    if (!embedded) contextB.resolve({ conversation_id: 'B', permission_mode: 'read-only' });
    modelsB.resolve({ models: [{ model: 'gpt-6-B' }] });
    await Promise.all([newContext, newModels]);
    if (!embedded) contextA.resolve({ conversation_id: 'A', permission_mode: 'full-access' });
    modelsA.resolve({ models: [{ model: 'gpt-6-A' }] });
    await Promise.all([oldContext, oldModels]);
    if (!embedded) {
      assert.equal(p.state.contextConv, 'B');
      assert.equal(p.state.context.permission_mode, 'read-only');
    }
    assert.equal(p.state.models.codex[0].model, 'gpt-6-B');
    assert.equal(p.state.modelsConv.codex, 'B');
  });
}

test('switching A → B → A before the first context returns never blocks the next read', async () => {
  const original = deferred();
  const calls = [];
  const p = panel({ request: url => {
    if (url.pathname === '/api/state') return { sessions: [], changed: true };
    const cid = url.searchParams.get('conversation_id');
    calls.push(cid);
    if (calls.length === 1) return original.promise;
    return { conversation_id: cid, permission_mode: 'read-only' };
  } });
  p.state.conversationId = 'A';
  const first = p.loadContext();
  await Promise.all([p.selectConversation('B'), p.selectConversation('A')]);
  original.resolve({ conversation_id: 'A', permission_mode: 'full-access' });
  await first;
  assert.deepEqual(calls, ['A', 'A']);
  assert.equal(p.state.contextConv, 'A');
  assert.equal(p.state.context.permission_mode, 'read-only');
  await p.loadContext();
  assert.equal(calls.length, 3);
});

for (const embedded of [false, true]) {
  test(`switching conversations discards the previous menu even on failure (embedded=${embedded})`, async () => {
    const p = panel({ embedded, request: (target, args) => {
      const name = embedded ? target : target.pathname;
      const cid = embedded ? args.conversation_id : target.searchParams.get('conversation_id');
      if (name.includes('models')) {
        if (cid === 'B') throw Error('catalog unavailable');
        return { models: [{ model: 'gpt-6-A' }] };
      }
      return { sessions: [], conversation_id: cid, permission_mode: 'read-only' };
    } });
    p.state.conversationId = 'A';
    await p.loadModels('codex');
    assert.equal(p.state.models.codex[0].model, 'gpt-6-A');
    await p.selectSession('S', 'B');
    assert.equal(p.state.models.codex, null);
    await p.loadModels('codex');
    assert.equal(p.state.models.codex, null);
    assert.equal(p.state.contextConv, 'B');
    assert.equal(p.state.context.permission_mode, 'read-only');
  });
}

for (const reportedId of ['A', '']) {
  test(`embedded state failure cannot relabel old settings (reported ID=${reportedId || 'empty'})`, async () => {
    const p = panel({ embedded: true, request: (_, args) => {
      if (args.conversation_id === 'B') throw Error('host unavailable');
      return { sessions: [], conversation_id: reportedId, permission_mode: 'full-access' };
    } });
    await p.selectConversation('A');
    assert.equal(p.state.context.permission_mode, 'full-access');
    await p.selectConversation('B');
    assert.notEqual(p.state.context?.permission_mode, 'full-access');
    assert.equal(p.state.error, 'host unavailable');
  });
}
