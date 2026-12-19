// Manual smoke test for the embedded MCP Apps transport (Antigravity-style host).
// Usage: node tests/embedded_smoke.mjs http://127.0.0.1:18424/
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const base = process.argv[2] || 'http://127.0.0.1:18424/';
const chromePath = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const debugPort = 9231;
const profile = mkdtempSync(join(tmpdir(), 'monitor-embedded-smoke-'));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const appHtml = await (await fetch(new URL('/', base))).text();
const state = {
  language: 'zh-CN', changed: true, fingerprint: 'embedded-fp-1', server_time_ms: Date.now(),
  conversation_id: 'embedded-conv', history_query: '', supports_history_previews: true,
  next_codex_speed: 'fast', next_codex_effort: 'high', codex_model_policy: 'inherit_only',
  default_codex_model: null, route_executor: 'codex', default_executor: 'ask', workspace_mode: 'worktree',
  permission_mode: 'workspace-write', dispatch_enabled: true,
  account_switch: { plan_active: true, remaining_percent: 5.0, threshold_percent: 6, release_percent: 10,
    quota_source: 'codexpanel', account: { account_id: 'acc-test', email: 'test@example.com', label: 'test@example.com' },
    switch_seq: 1, switched_at_ms: 0, last_switch: { ts: '', to_id: '', detected_at_ms: 0 } },
  dsh_allow_subagents: true, default_dsh_model: null, next_dsh_effort: 'high',
  pending_choice: { dispatch_id: 'pending-choice-1', cwd: 'D:\\test\\project', prompt: '请选择执行器测试', mode: 'write', effort: 'high' },
  executors: { codex: { available: true, version: 'test' }, dsh: { available: true } },
  thread_leases: [{ thread_id: 'embedded-session-1', executor: 'codex', owner: 'external', owner_label: '外部应用',
    dispatch_id: 'dispatch-conflict', conversation: 'embedded-conv', pid: null, acquired_ms: Date.now() - 20000,
    heartbeat_ms: Date.now() - 5000, expires_ms: Date.now() + 25000, state: 'conflict', stale: false,
    heartbeat_age_ms: 5000, note: 'thread/resume: already has an active writer' }],
  sessions: [{
    session_id: 'embedded-session-1', conversation_id: 'embedded-conv', executor: 'codex', status: 'completed',
    model: 'gpt-6.3-astra', effort: 'high', cwd: 'D:\\test\\project', updated_fmt: '2026-12-18 12:00',
    turns: [{
      turn_id: 'turn-1', dispatch_id: 'dispatch-1', executor: 'codex', status: 'completed', model: 'gpt-6.3-astra',
      effort: 'high', prompt: '嵌入式 MCP 桥接测试',
      final_message: '## 嵌入模式正常\n- [x] 最终回复直接显示\n- [ ] 执行过程默认折叠\n\n```js\nconst answer = 42;\n```\n\n```diff\n- old line\n+ new line\n```',
      final_message_revision: 'rev-1', compact_action: { state: 'idle', turn_id: 'native-turn-1', error: '' },
      pending_questions: [{
        question_id: 'q-1', attempt_id: 'att-1', kind: 'user_input', source: 'dsh_question', revision: 3,
        notification_state: 'pending', reply_route: 'live_steer',
        questions: [{ id: '1', header: '测试问题', question: '请选择一项', options: [{ label: 'A', description: '' }, { label: 'B', description: '' }], allow_free_text: true }]
      }],
      attempt_count: 2, max_attempts: 3, retry_state: 'scheduled', next_retry_ms: Date.now() + 15000,
      failure_stage: 'prelaunch', last_error_kind: 'capacity', last_error: 'server is overloaded (capacity)', dead_letter: 0,
      omitted_events: 3,
      cmd_count: 1, duration_s: 65, tokens: { input: 1200, cached: 800, total: 1500 }, files: [{ path: 'a.txt', kind: 'edit' }],
      events: [{ kind: 'commentary', text: '正在检查嵌入式桥接' }, { kind: 'command', cmd: 'Get-ChildItem', phase: 'returned', exit_code: 0, duration_s: 0.2 }, { kind: 'file_change', changes: [{ path: 'a.txt', kind: 'edit', diff: '- old line\n+ new line' }] }]
    }]
  }]
};
const extraState = { ...state, executor: 'dsh', default_dsh_model: 'deepseek-flash', route_executor: 'dsh', dsh_allow_subagents: true, sessions: [{ ...state.sessions[0], executor: 'dsh', turns: [{ ...state.sessions[0].turns[0], executor: 'dsh', model: 'deepseek-flash', effort: 'max', final_message: 'DSH 嵌入模式正常' }] }] };
const rx = /["&]/g;
const escAttr = (s) => s.replace(rx, (c) => (c === '"' ? '&quot;' : '&amp;'));
const harness = [
  '<!doctype html><html><head><meta charset="utf-8"><style>html,body{margin:0;height:100%}iframe{width:1280px;height:900px;border:0;display:block}</style></head><body>',
  `<iframe id="appFrame" srcdoc="${escAttr(appHtml)}"></iframe>`,
  '<script>',
  'const state = ' + JSON.stringify(state) + ';',
  'const dshState = ' + JSON.stringify(extraState) + ';',
  'let embedded = false, calls = 0; const log = [];',
  'window.addEventListener("message", (event) => {',
  '  const msg = event.data; if (!msg || msg.jsonrpc !== "2.0") return;',
  '  const reply = (result) => event.source.postMessage({ jsonrpc: "2.0", id: msg.id, result }, "*");',
  '  if (msg.method === "ui/initialize") { embedded = true; reply({ protocolVersion: "2026-01-26", hostInfo: { name: "HarnessTest", version: "1" }, hostCapabilities: {}, hostContext: { theme: "light" } }); return; }',
  '  if (msg.method === "tools/call") {',
  '    calls++; const name = msg.params && msg.params.name; const args = (msg.params && msg.params.arguments) || {}; log.push({ name, args });',
  '    if (name === "get_codex_state") { reply({ content: [], structuredContent: state }); return; }',
  '    if (name === "set_monitor_executor" || name === "confirm_monitor_dispatch") { state.route_executor = args.executor || "dsh"; state.executor = state.route_executor; if (state.route_executor === "dsh") { state.default_dsh_model = "deepseek-flash"; state.next_dsh_effort = "max"; } reply({ content: [], structuredContent: { ok: true, context: state } }); return; }',
  '    if (name === "save_write_sandbox") { state.permission_mode = args.write_sandbox || "workspace-write"; reply({ content: [], structuredContent: { ok: true, context: state } }); return; }',
  '    if (name === "set_dispatch_gate") { state.dispatch_enabled = !!args.enabled; reply({ content: [], structuredContent: { ok: true, dispatch_enabled: state.dispatch_enabled, conversation_id: state.conversation_id, context: { ...state } } }); return; }',
  '    if (name === "clear_project_records") { if (!args.confirmation) reply({ content: [], structuredContent: { confirmation: "pc-1", count: 1 } }); else if (args.confirmation === "pc-1") reply({ content: [], structuredContent: { cleared: true, count: 1, dispatch_ids: ["dispatch-1"] } }); else reply({ content: [], structuredContent: { error: "bad confirmation" } }); return; }',
  '    if (name === "list_codex_models") { reply({ content: [], structuredContent: { models: [{ model: "gpt-6.3-astra", displayName: "GPT-6.3-Astra", efforts: ["low", "medium", "high", "ultra", "persistent"], configured: true }] } }); return; }',
  '    if (name === "list_dsh_models") { reply({ content: [], structuredContent: { models: [{ model: "deepseek-flash", displayName: "DeepSeek-V4.1-Flash", efforts: ["off", "low", "high", "max"], configured: true }] } }); return; }',
  '    if (name === "get_model_diagnostics") { reply({ content: [], structuredContent: { model: "gpt-6.3-astra", capacity: { status: "available", retries_15m: 0 }, fingerprint: { status: "missing" }, behavior: { status: "available", latency_ms: 1200 } } }); return; }',
  '    if (name === "get_retry_queue") { reply({ content: [], structuredContent: { jobs: [{ id: "dispatch-dead", conversation: "embedded-conv", executor: "codex", mode: "read-only", attempt_count: 2, max_attempts: 3, next_retry_ms: null, last_error_kind: "network", last_error: "connection reset", failure_stage: "prelaunch", retry_state: "dead_letter", dead_letter: 1, prompt: "重试测试任务" }], summary: { scheduled: 0, dead_letter: 1, total: 1 }, base_seconds: 30 } }); return; }',
  '    if (name === "get_approval_policy") { reply({ content: [], structuredContent: { conversation_id: "embedded-conv", mode: "auto_readonly", timeout_s: 30, timeout_action: "deny", modes: ["ask_all", "auto_readonly", "auto_all", "deny_all"], mode_labels: { ask_all: "全部需确认", auto_readonly: "只读自动放行，写入需确认", auto_all: "全部自动放行", deny_all: "全部自动拒绝" }, audit: [{ id: 1, action: "auto_allow", risk: "read_only", policy: "auto_readonly", reason: "只读命令：git status --short", dispatch_id: "dispatch-1", created_ms: Date.now() - 1000 }] } }); return; }',
  '    if (name === "save_approval_policy") { reply({ content: [], structuredContent: { ok: true, policy: { mode: args.mode, timeout_s: args.timeout_s, timeout_action: args.timeout_action, audit: [] }, context: { ...state, approval_mode: args.mode, approval_timeout_s: args.timeout_s, approval_timeout_action: args.timeout_action } } }); return; }',
  '    if (name === "release_thread_lease") { reply({ content: [], structuredContent: { ok: true, released: true, was_conflict: true, leases: [] } }); return; }',
  '    if (name === "retry_monitor_dispatch") { reply({ content: [], structuredContent: { ok: true, dispatch_id: args.dispatch_id, queue: { jobs: [], summary: { scheduled: 0, dead_letter: 0, total: 0 } } } }); return; }',
  '    if (name === "abandon_monitor_dispatch") { reply({ content: [], structuredContent: { ok: true, abandoned: true, queue: { jobs: [], summary: { scheduled: 0, dead_letter: 0, total: 0 } } } }); return; }',
  '    if (name === "get_monitor_events") { reply({ content: [], structuredContent: { events: [{ kind: "commentary", text: "更早事件" }], start: 0, end: 3 } }); return; }',
  '    if (name === "get_monitor_text") { reply({ content: [], structuredContent: { text: "完整最终回复", next: null } }); return; }',
  '    if (name === "reply_to_monitor_question" || name === "approve_dsh_action") { reply({ content: [], structuredContent: { reply_receipt: { reply_id: args.reply_id, state: "accepted" }, requested: true } }); return; }',
  '    if (name === "compact_codex_context" || name === "compact_dsh_context") { reply({ content: [], structuredContent: { state: "running" } }); return; }',
  '    if (name === "delete_monitor_chat") { reply({ content: [], structuredContent: { confirmation: "tok-1", count: 1, executor: "codex", native: true } }); return; }',
  '    if (name === "save_global_defaults" || name === "save_new_chat_models" || name === "cancel_pending_dispatch") { reply({ content: [], structuredContent: { ok: true } }); return; }',
  '    reply({ content: [], structuredContent: { ok: true } }); return;',
  '  }',
  '});',
  'window.__host = { get embedded() { return embedded; }, get calls() { return calls; }, get log() { return log; }, useDsh() { state.sessions = dshState.sessions; state.executor = "dsh"; state.route_executor = "dsh"; state.default_dsh_model = "deepseek-flash"; state.next_dsh_effort = "max"; } };',
  '</script></body></html>',
].join('\n');
const harnessPath = join(profile, 'harness.html');
writeFileSync(harnessPath, harness, 'utf8');

const chrome = spawn(chromePath, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--disable-extensions', '--disable-background-networking', '--allow-file-access-from-files',
  '--window-size=1280,900', `--remote-debugging-port=${debugPort}`, `--user-data-dir=${profile}`, 'about:blank',
], { stdio: 'ignore' });

async function getTarget() {
  for (let i = 0; i < 60; i++) {
    try { const list = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json(); const page = list.find((t) => t.type === 'page'); if (page) return page; } catch {}
    await sleep(200);
  }
  throw new Error('Chrome target unavailable');
}
class Cdp {
  constructor(ws) { this.ws = ws; this.seq = 0; this.pending = new Map(); this.errors = []; }
  static async connect(url) {
    const ws = new WebSocket(url); await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    const c = new Cdp(ws);
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && c.pending.has(msg.id)) { const p = c.pending.get(msg.id); c.pending.delete(msg.id); msg.error ? p.reject(new Error(msg.error.message)) : p.resolve(msg.result); }
      else if (msg.method === 'Runtime.exceptionThrown') c.errors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || 'exception');
      else if (msg.method === 'Log.entryAdded' && msg.params?.entry?.level === 'error') c.errors.push(msg.params.entry.text);
    };
    return c;
  }
  send(method, params = {}) { return new Promise((resolve, reject) => { const id = ++this.seq; this.pending.set(id, { resolve, reject }); this.ws.send(JSON.stringify({ id, method, params })); }); }
  async eval(expression, contextId) { const p = { expression, awaitPromise: true, returnByValue: true }; if (contextId) p.contextId = contextId; const r = await this.send('Runtime.evaluate', p); if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text); return r.result?.value; }
  async waitFor(expression, timeoutMs = 12000, contextId) { const start = Date.now(); while (Date.now() - start < timeoutMs) { try { if (await this.eval(expression, contextId)) return true; } catch {} await sleep(200); } return false; }
}
let cdp;
try {
  const target = await getTarget();
  cdp = await Cdp.connect(target.webSocketDebuggerUrl);
  await cdp.send('Runtime.enable'); await cdp.send('Log.enable'); await cdp.send('Page.enable');
  await cdp.send('Page.navigate', { url: 'file:///' + harnessPath.replace(/\\/g, '/') });
  let frameCtx = null;
  for (let i = 0; i < 60 && !frameCtx; i++) {
    const result = await cdp.eval(`(() => { const f = document.querySelector('#appFrame'); return f && f.contentDocument && f.contentDocument.querySelector('#feed .reply-row') ? true : false; })()`);
    if (result) {
      const contexts = await cdp.send('Runtime.evaluate', { expression: 'document.querySelector("#appFrame").contentWindow', returnByValue: false });
      frameCtx = contexts.result?.objectId;
      break;
    }
    await sleep(250);
  }
  if (!frameCtx) throw new Error('embedded iframe did not render feed');
  const pendingModal = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; return { open: d.querySelector('#modalRoot')?.classList.contains('open'), text: d.querySelector('#modalRoot')?.textContent || '' }; })()`);
  if (!pendingModal.open || !/选择执行器/.test(pendingModal.text)) throw new Error('pending choice modal missing: ' + JSON.stringify(pendingModal));
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="pending-later"]')?.click(); return true; })()`);
  const rendered = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; return { rows: d.querySelectorAll('.reply-row').length, finalText: d.querySelector('.final-card')?.textContent || '', open: d.querySelector('.exec-card')?.classList.contains('open'), host: window.__host.embedded, calls: window.__host.calls }; })()`);
  if (!rendered.rows || !/嵌入模式正常/.test(rendered.finalText) || rendered.open || !rendered.host || rendered.calls < 1) throw new Error('embedded render mismatch: ' + JSON.stringify(rendered));
  const rich = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; return { codeBlock: !!d.querySelector('.final-card .code-block'), keyword: !!d.querySelector('.final-card .hl-keyword'), task: !!d.querySelector('.final-card .task-item'), diff: !!d.querySelector('.final-card .diff-block'), filePreview: !!d.querySelector('.final-card .file-change-item'), compactBtn: !!d.querySelector('[data-action="compact"]'), lazyCollapsed: (d.querySelector('.exec-body')?.textContent || '') === '', textBtn: !!d.querySelector('[data-action="load-text"]'), questionCard: !!d.querySelector('.question-card') }; })()`);
  if (!Object.values(rich).every(Boolean)) throw new Error('rich rendering/actions missing: ' + JSON.stringify(rich));
  const accountBanner = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const el = d.querySelector('#accountSwitchBanner'); return !!el && !el.classList.contains('hidden') && /计划切号/.test(el.textContent) && /5%/.test(el.textContent) && /CodexPanel/.test(el.textContent); })()`, 4000);
  if (!accountBanner) throw new Error('account switch plan banner missing');
  const orchestrationUi = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const box = d.querySelector('.retry-box'); const banner = d.querySelector('#leaseBanner'); return { retryBox: !!box && /下次重试/.test(box.textContent) && /2\\/3/.test(box.textContent), retryTag: /2\\/3/.test(d.querySelector('.reply-head')?.textContent || ''), lease: !!banner && !banner.classList.contains('hidden') && /外部应用/.test(banner.textContent) && /写冲突/.test(banner.textContent) && !!banner.querySelector('[data-action="release-lease"]') }; })()`);
  if (!orchestrationUi.retryBox || !orchestrationUi.retryTag || !orchestrationUi.lease) throw new Error('orchestration UI missing: ' + JSON.stringify(orchestrationUi));
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#leaseBanner [data-action="release-lease"]')?.click(); return true; })()`);
  const leaseReleased = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'release_thread_lease' && c.args.thread_id === 'embedded-session-1')`);
  if (!leaseReleased) throw new Error('lease release did not reach embedded tool');
  // Incremental rendering: mark the existing turn DOM, focus the question textarea, then wait for polls.
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('.reply-row').__keepMarker = 'kept'; const t = d.querySelector('.question-card .q-text'); t.focus(); t.value = '持续输入中'; t.setSelectionRange(2, 2); t.dispatchEvent(new Event('input', { bubbles: true })); return true; })()`);
  await sleep(2400);
  const focusKept = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const t = d.querySelector('.question-card .q-text'); return { marker: d.querySelector('.reply-row')?.__keepMarker || '', focused: d.activeElement === t, value: t?.value || '', caret: t?.selectionStart }; })()`);
  if (focusKept.marker !== 'kept' || !focusKept.focused || focusKept.value !== '持续输入中' || focusKept.caret !== 2) throw new Error('incremental render/focus protection failed: ' + JSON.stringify(focusKept));
  const clicks = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('.exec-toggle')?.click(); d.querySelector('#modelChip')?.click(); return true; })()`);
  const opened = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('.exec-card')?.classList.contains('open') && !d.querySelector('#modelMenu').hidden && d.querySelector('#modelMenu').textContent.includes('GPT-6.3-Astra'); })()`);
  if (!opened) throw new Error('embedded interactions failed');
  const iconsReady = () => cdp.waitFor(`(() => {
    const d = document.querySelector('#appFrame').contentDocument;
    const pairs = [['.session .mini-tag img', '#iconCodexTop'], ['.reply-avatar', '#iconCodexTop'],
                   ['#modelMenu .menu-orb-img', '#modelOrb']];
    return pairs.every(([selector, reference]) => {
      const img = d.querySelector(selector);
      return img?.complete && img.naturalWidth > 0 && img.src === d.querySelector(reference)?.src;
    });
  })()`, 4000);
  if (!await iconsReady()) throw new Error('Codex session, reply or model icon missing');
  const expandedContent = await cdp.waitFor(`!!document.querySelector('#appFrame').contentDocument.querySelector('.exec-body [data-action="load-history"]')`);
  if (!expandedContent) throw new Error('lazy expanded exec body missing history button');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#modelChip')?.click(); d.querySelector('#toolboxToggle')?.click(); return true; })()`);
  const drawer = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#app')?.classList.contains('drawer-open') && d.querySelector('#drawerBody')?.textContent.includes('Codex 模型诊断') && d.querySelector('#drawerBody')?.textContent.includes('正常'); })()`);
  if (!drawer) throw new Error('embedded diagnostics failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-tab="retries"]')?.click(); return true; })()`);
  const retriesSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#drawerBody')?.textContent.includes('自动重试 / 死信') && d.querySelector('#drawerBody')?.textContent.includes('dispatch-dead'); })()`);
  if (!retriesSeen) throw new Error('embedded retry/dead-letter drawer failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-tab="approvals"]')?.click(); return true; })()`);
  const approvalsSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#drawerBody')?.textContent.includes('人工审批策略') && d.querySelector('#drawerBody')?.textContent.includes('只读命令：git status'); })()`);
  if (!approvalsSeen) throw new Error('embedded approval drawer failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="save-approval"]')?.click(); return true; })()`);
  const approvalSaved = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'save_approval_policy' && c.args.conversation_id === 'embedded-conv')`);
  if (!approvalSaved) throw new Error('approval policy save did not reach embedded tool');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#drawerClose')?.click(); d.querySelector('.question-card [data-q-option]')?.click(); const q = d.querySelector('.question-card [data-q-option]'); if (q) q.checked = true; q?.dispatchEvent(new Event('change', { bubbles: true })); const t = d.querySelector('.question-card .q-text'); if (t) { t.value = '补充说明'; t.dispatchEvent(new Event('input', { bubbles: true })); } d.querySelector('.question-card [data-action="submit-question"]')?.click(); return true; })()`);
  const answered = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'reply_to_monitor_question' && Array.isArray(c.args.answers && c.args.answers['1']) && c.args.answers['1'].includes('A'))`);
  if (!answered) throw new Error('question reply did not reach embedded tool');
  const compacted = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="compact"]')?.click(); return true; })()`);
  const compactSeen = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'compact_codex_context' && c.args.turn_id === 'native-turn-1')`);
  if (!compactSeen) throw new Error('compact action did not reach embedded tool');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="load-history"]')?.click(); return true; })()`);
  const historySeen = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'get_monitor_events') && document.querySelector('#appFrame').contentDocument.querySelector('#feed').textContent.includes('更早事件')`);
  if (!historySeen) throw new Error('history pagination failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="load-text"]')?.click(); return true; })()`);
  const textSeen = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'get_monitor_text') && document.querySelector('#appFrame').contentDocument.querySelector('.final-card')?.textContent.includes('完整最终回复')`);
  if (!textSeen) throw new Error('full text pagination failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#moreBtn')?.click(); d.querySelector('[data-action="open-defaults"]')?.click(); return true; })()`);
  const defaultsSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#modalRoot')?.classList.contains('open') && !!d.querySelector('#defCodexModel'); })()`);
  if (!defaultsSeen) throw new Error('embedded defaults modal failed');
  await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#modalRoot .modal'); return !!(m && m.contains(d.activeElement)); })()`, 4000);
  const modalFocus = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#modalRoot .modal'); return { inside: !!m && m.contains(d.activeElement), labelled: !!m?.getAttribute('aria-labelledby'), described: !!m?.getAttribute('aria-describedby') }; })()`);
  if (!modalFocus.inside || !modalFocus.labelled || !modalFocus.described) throw new Error('modal accessibility/focus failed: ' + JSON.stringify(modalFocus));
  await cdp.eval(`(() => { document.querySelector('#appFrame').contentDocument.querySelector('[data-action="save-defaults"]')?.click(); return true; })()`);
  const defaultsSaved = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'save_global_defaults') && window.__host.log.filter((c) => c.name === 'save_new_chat_models').length >= 2`);
  if (!defaultsSaved) throw new Error('embedded defaults save failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#moreBtn')?.click(); d.querySelector('[data-action="delete-session"]')?.click(); return true; })()`);
  const deleteSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#modalRoot')?.textContent.includes('确认永久删除'); })()`);
  if (!deleteSeen) throw new Error('embedded delete preview modal failed');
  await cdp.eval(`(() => { document.querySelector('#appFrame').contentDocument.querySelector('[data-action="modal-close"]')?.click(); return true; })()`);
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const item = d.querySelector('#railScroll .session'); item?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 120, clientY: 160 })); return true; })()`);
  const ctxMenuSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#sessionContextMenu'); return !!m && !m.hidden && /删除任务记录/.test(m.textContent); })()`);
  if (!ctxMenuSeen) throw new Error('session right-click context menu missing');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#sessionContextMenu [data-action="delete-session-ctx"]')?.click(); return true; })()`);
  const ctxDeleteSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#modalRoot')?.textContent.includes('删除当前任务记录') && d.querySelector('#modalRoot')?.textContent.includes('确认永久删除'); })()`, 12000);
  if (!ctxDeleteSeen) throw new Error('context-menu delete preview modal failed');
  await cdp.eval(`(() => { document.querySelector('#appFrame').contentDocument.querySelector('[data-action="modal-close"]')?.click(); return true; })()`);
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const head = d.querySelector('#railScroll .proj-head'); head?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 80, clientY: 100 })); return true; })()`);
  const groupMenuSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#sessionContextMenu'); return !!m && !m.hidden && /清空此分组/.test(m.textContent); })()`);
  if (!groupMenuSeen) throw new Error('folder right-click clear menu missing');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#sessionContextMenu [data-action="clear-project-ctx"]')?.click(); return true; })()`);
  const groupPreview = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const root = d.querySelector('#modalRoot'); return !!root && root.classList.contains('open') && root.textContent.includes('清空该分组的 Monitor 记录') && root.textContent.includes('不会删除磁盘文件夹') && /清空记录/.test(root.textContent); })()`, 12000);
  if (!groupPreview) throw new Error('folder clear preview modal failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="project-clear-confirm"]')?.click(); return true; })()`);
  const groupArmed = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return /再次点击确认清空/.test(d.querySelector('[data-action="project-clear-confirm"]')?.textContent || ''); })()`);
  if (!groupArmed) throw new Error('folder clear confirm arming failed');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('[data-action="project-clear-confirm"]')?.click(); return true; })()`);
  const groupCleared = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'clear_project_records' && c.args.confirmation === 'pc-1') && !document.querySelector('#appFrame').contentDocument.querySelector('#modalRoot')?.classList.contains('open')`, 12000);
  if (!groupCleared) throw new Error('folder clear did not complete through host tool');
  const permDefault = await cdp.eval(`document.querySelector('#appFrame').contentDocument.querySelector('#permName')?.textContent || ''`);
  if (permDefault !== '工作区内修改') throw new Error('default permission label mismatch: ' + permDefault);
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; if (d.querySelector('#permMenu').hidden) d.querySelector('#permChip')?.click(); return true; })()`);
  const permMenuSeen = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#permMenu'); return !m.hidden && /仅可查看/.test(m.textContent) && /工作区内修改/.test(m.textContent) && /完全权限/.test(m.textContent); })()`, 4000);
  if (!permMenuSeen) throw new Error('permission menu missing options');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#permMenu [data-mode="read-only"]')?.click(); return true; })()`);
  const permSaved = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'save_write_sandbox' && c.args.write_sandbox === 'read-only') && document.querySelector('#appFrame').contentDocument.querySelector('#permName')?.textContent === '仅可查看'`, 6000);
  if (!permSaved) throw new Error('permission save/update failed');
  const gateOn = await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; const b = d.querySelector('#dispatchGateBtn'); return { visible: !!b && getComputedStyle(b).display !== 'none', on: !!b && b.classList.contains('on'), text: d.querySelector('#dispatchGateLong')?.textContent || '' }; })()`);
  if (!gateOn.visible || !gateOn.on || !/已开启/.test(gateOn.text)) throw new Error('dispatch gate chip initial state wrong: ' + JSON.stringify(gateOn));
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#dispatchGateBtn')?.click(); return true; })()`);
  const gateOff = await cdp.waitFor(`window.__host.log.some((c) => c.name === 'set_dispatch_gate' && c.args.enabled === false) && (() => { const d = document.querySelector('#appFrame').contentDocument; const b = d.querySelector('#dispatchGateBtn'); return !!b && !b.classList.contains('on') && /开启派单/.test(d.querySelector('#dispatchGateLong')?.textContent || ''); })()`);
  if (!gateOff) throw new Error('dispatch gate did not turn off');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#dispatchGateBtn')?.click(); return true; })()`);
  const gateBack = await cdp.waitFor(`window.__host.log.filter((c) => c.name === 'set_dispatch_gate' && c.args.enabled === true).length >= 1 && (() => { const d = document.querySelector('#appFrame').contentDocument; const b = d.querySelector('#dispatchGateBtn'); return !!b && b.classList.contains('on') && /已开启/.test(d.querySelector('#dispatchGateLong')?.textContent || ''); })()`);
  if (!gateBack) throw new Error('dispatch gate did not turn back on');
  // Switching the route to DSH while viewing a Codex turn must show DSH models, not GPT models.
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; d.querySelector('#btnDsh')?.click(); return true; })()`);
  const dshRoute = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; return d.querySelector('#btnDsh')?.classList.contains('active') && d.querySelector('#app')?.classList.contains('exec-dsh') && /DeepSeek/.test(d.querySelector('#modelName')?.textContent || ''); })()`, 8000);
  if (!dshRoute) throw new Error('DSH route did not switch composer/model');
  await cdp.eval(`(() => { const d = document.querySelector('#appFrame').contentDocument; if (d.querySelector('#modelMenu').hidden) d.querySelector('#modelChip')?.click(); return true; })()`);
  const dshMenu = await cdp.waitFor(`(() => { const d = document.querySelector('#appFrame').contentDocument; const m = d.querySelector('#modelMenu'); return !m.hidden && /DeepSeek-V4\\.1-Flash/.test(m.textContent) && !/GPT-6\\.3-Astra/.test(m.textContent) && !/跟随配置/.test(m.textContent); })()`, 8000);
  if (!dshMenu) throw new Error('DSH model menu did not switch to DeepSeek models');
  if (!await iconsReady()) throw new Error('DSH model switch changed or lost an icon');
  // Keep the first reply visible after its Markdown cache entry is evicted.
  // The last two blocks share cached HTML. Never write to the system clipboard.
  const code = '> ```js\n> const msg = "<中文>🚀";\n> ```\n\n```diff\n-before\n\n+after\n```';
  const replies = [code, ...Array.from({ length: 81 }, (_, i) => 'reply ' + i), '```\nrepeat\n```', '```\nrepeat\n```'];
  const copyTurns = replies.map((final_message, i) => ({ turn_id: 'copy-' + i, status: 'completed', final_message }));
  await cdp.eval(`(() => {
    state.sessions[0].turns = ${JSON.stringify(copyTurns)};
    document.querySelector('#appFrame').contentDocument.querySelector('#refreshBtn').click();
  })()`);
  if (!await cdp.waitFor(`document.querySelector('#appFrame').contentDocument.querySelectorAll('#feed .copy-code').length === 4`)) {
    throw new Error('copy test replies did not render');
  }
  const copied = await cdp.eval(`(() => {
    const frame = document.querySelector('#appFrame').contentWindow;
    const writes = [];
    Object.defineProperty(frame.navigator, 'clipboard', { configurable: true, value: { writeText: async text => writes.push(text) } });
    try {
      frame.document.querySelectorAll('#feed .copy-code').forEach(button => button.click());
      return writes;
    } finally { delete frame.navigator.clipboard; }
  })()`);
  if (JSON.stringify(copied) !== JSON.stringify(['const msg = "<中文>🚀";', '-before\n\n+after', 'repeat', 'repeat'])) {
    throw new Error('copy after cache eviction or reuse failed: ' + JSON.stringify(copied));
  }
  if (cdp.errors.length) throw new Error('console errors: ' + cdp.errors.join(' | '));
  console.log(JSON.stringify({ ok: true, rendered, opened, drawer, pendingModal: true, answered, compactSeen, historySeen, textSeen, defaultsSeen, defaultsSaved, deleteSeen, ctxMenuSeen, ctxDeleteSeen, groupMenuSeen, groupPreview, groupCleared, gateOn, gateOff, gateBack, dshRoute, dshMenu }, null, 2));
} catch (err) {
  console.error('EMBEDDED_SMOKE_FAILED:', err.message);
  if (cdp?.errors?.length) console.error('Console errors:', cdp.errors);
  process.exitCode = 1;
} finally {
  try { cdp?.ws.close(); } catch {}
  try { chrome.kill(); } catch {}
  await sleep(200);
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
}
