// Manual browser smoke test for the new Monitor panel.
// Usage: node tests/ui_smoke.mjs http://127.0.0.1:18424/
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const base = process.argv[2] || 'http://127.0.0.1:18424/';
const chromePath = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const debugPort = 9229;
const profile = mkdtempSync(join(tmpdir(), 'monitor-ui-smoke-'));
const chrome = spawn(chromePath, [
  '--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
  '--disable-extensions', '--disable-background-networking', '--window-size=1280,900',
  `--remote-debugging-port=${debugPort}`, `--user-data-dir=${profile}`, 'about:blank',
], { stdio: 'ignore' });

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function getTarget() {
  for (let i = 0; i < 60; i++) {
    try {
      const list = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
      const page = list.find((t) => t.type === 'page');
      if (page) return page;
    } catch {}
    await sleep(200);
  }
  throw new Error('Chrome debugging target not available');
}

class Cdp {
  constructor(ws) { this.ws = ws; this.seq = 0; this.pending = new Map(); this.errors = []; }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
    const cdp = new Cdp(ws);
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && cdp.pending.has(msg.id)) {
        const p = cdp.pending.get(msg.id); cdp.pending.delete(msg.id);
        if (msg.error) p.reject(new Error(msg.error.message)); else p.resolve(msg.result);
      } else if (msg.method === 'Runtime.exceptionThrown') {
        cdp.errors.push(msg.params?.exceptionDetails?.exception?.description || msg.params?.exceptionDetails?.text || 'exception');
      } else if (msg.method === 'Log.entryAdded' && msg.params?.entry?.level === 'error') {
        cdp.errors.push(msg.params.entry.text);
      }
    };
    return cdp;
  }
  send(method, params = {}) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq;
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const r = await this.send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
    return r.result?.value;
  }
  async waitFor(expression, timeoutMs = 12000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      if (await this.eval(expression)) return true;
      await sleep(200);
    }
    return false;
  }
}

let cdp;
try {
  const target = await getTarget();
  cdp = await Cdp.connect(target.webSocketDebuggerUrl);
  await cdp.send('Runtime.enable');
  await cdp.send('Log.enable');
  await cdp.send('Page.enable');
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await cdp.send('Page.navigate', { url: base });
  const loaded = await cdp.waitFor(`document.querySelectorAll('#feed .reply-row').length > 0`);
  if (!loaded) throw new Error('feed did not load');
  const sidebar = await cdp.eval(`(() => {
    const groups = Array.from(document.querySelectorAll('.proj-group'));
    const collapsed = groups.filter((g) => g.classList.contains('collapsed'));
    const names = groups.map((g) => g.querySelector('.proj-name')?.textContent || '');
    const folder = !!document.querySelector('.proj-head svg.proj-folder');
    let expanded = false;
    if (collapsed[0]) {
      collapsed[0].querySelector('.proj-head').click();
      expanded = !collapsed[0].classList.contains('collapsed');
    }
    return { count: groups.length, collapsed: collapsed.length, names, folder, expanded };
  })()`);
  if (sidebar.count < 2 || !sidebar.folder || sidebar.collapsed < 1 || !sidebar.expanded) throw new Error('project grouping failed: ' + JSON.stringify(sidebar));
  const summary = await cdp.eval(`(() => {
    const card = document.querySelector('.exec-card');
    const btn = card && card.querySelector('.exec-toggle');
    const before = !!(card && card.classList.contains('open'));
    const lazyCollapsed = card ? card.querySelector('.exec-body').innerHTML.trim() === '' : false;
    if (btn) btn.click();
    const afterOpen = !!(card && card.classList.contains('open'));
    const bodyVisible = card ? getComputedStyle(card.querySelector('.exec-body')).display !== 'none' : false;
    const bodyFilledAfterOpen = card ? card.querySelector('.exec-body').innerHTML.trim().length > 0 : false;
    if (btn) btn.click();
    return { before, lazyCollapsed, afterOpen, bodyVisible, bodyFilledAfterOpen, finalVisible: !!document.querySelector('.final-card, .turn-note') };
  })()`);
  if (summary.before !== false || !summary.lazyCollapsed || summary.afterOpen !== true || !summary.bodyVisible || !summary.bodyFilledAfterOpen) throw new Error('exec expand/collapse failed: ' + JSON.stringify(summary));

  await cdp.eval(`(() => { const item = document.querySelector('#railScroll .session'); item?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 140, clientY: 180 })); return true; })()`);
  const ctxMenu = await cdp.waitFor(`(() => { const m = document.querySelector('#sessionContextMenu'); return !!m && !m.hidden && /删除任务记录/.test(m.textContent); })()`);
  if (!ctxMenu) throw new Error('session context menu did not open');
  await cdp.eval(`document.body.click()`);
  const ctxClosed = await cdp.waitFor(`document.querySelector('#sessionContextMenu').hidden`);
  if (!ctxClosed) throw new Error('session context menu did not close');
  await cdp.eval(`(() => { const head = document.querySelector('#railScroll .proj-head'); head?.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 80, clientY: 100 })); return true; })()`);
  const groupCtx = await cdp.waitFor(`(() => { const m = document.querySelector('#sessionContextMenu'); return !!m && !m.hidden && /清空此分组/.test(m.textContent); })()`);
  if (!groupCtx) throw new Error('folder context menu did not open');
  await cdp.eval(`document.body.click()`);
  await cdp.waitFor(`document.querySelector('#sessionContextMenu').hidden`, 3000);

  const routeDsh = await cdp.eval(`document.querySelector('#btnDsh').classList.contains('active')`);
  await cdp.eval(`document.querySelector('#modelChip').click()`);
  const menuPattern = routeDsh
    ? `!document.querySelector('#modelMenu').hidden && /DeepSeek/.test(document.querySelector('#modelMenu').textContent) && !/GPT-6\\.3-Astra/.test(document.querySelector('#modelMenu').textContent) && !/跟随配置/.test(document.querySelector('#modelMenu').textContent)`
    : `!document.querySelector('#modelMenu').hidden && /gpt-6\\.3-astra|跟随配置/.test(document.querySelector('#modelMenu').textContent)`;
  const modelOpen = await cdp.waitFor(menuPattern);
  if (!modelOpen) throw new Error('model menu did not open/load');
  if (!routeDsh) {
    const hasSpeed = await cdp.eval(`(() => { document.querySelector('#speedChip').click(); return !document.querySelector('#speedMenu').hidden && /Fast/.test(document.querySelector('#speedMenu').textContent); })()`);
    if (!hasSpeed) throw new Error('speed menu did not open');
  }
  await cdp.eval(`document.body.click()`);

await cdp.eval(`document.querySelector('#toolboxToggle').click()`);
const drawerOpen = await cdp.waitFor(`document.querySelector('#app').classList.contains('drawer-open') && /模型诊断/.test(document.querySelector('#drawerBody').textContent)`);
if (!drawerOpen) throw new Error('diagnostics drawer did not open');
await cdp.eval(`document.querySelector('[data-tab="retries"]').click()`);
const retryTab = await cdp.waitFor(`/自动重试 \\/ 死信/.test(document.querySelector('#drawerBody').textContent)`);
if (!retryTab) throw new Error('retry/dead-letter drawer did not open');
await cdp.eval(`document.querySelector('[data-tab="approvals"]').click()`);
const approvalTab = await cdp.waitFor(`/人工审批策略/.test(document.querySelector('#drawerBody').textContent)`);
if (!approvalTab) throw new Error('approval policy drawer did not open');
await cdp.eval(`document.querySelector('#drawerClose').click()`);

  await cdp.eval(`document.querySelector('#moreBtn').click()`);
  await cdp.eval(`document.querySelector('[data-action="open-defaults"]').click()`);
  const defaultsOpen = await cdp.waitFor(`document.querySelector('#modalRoot').classList.contains('open') && !!document.querySelector('#defCodexModel') && !!document.querySelector('#defDshAgents')`, 45000);
  if (!defaultsOpen) throw new Error('new chat defaults modal did not open');
  const gptLoaded = await cdp.waitFor(`(() => { const sel = document.querySelector('#defCodexModel'); return !!sel && [...sel.options].some((o) => /GPT-6/.test(o.textContent)); })()`, 45000);
  if (!gptLoaded) throw new Error('Codex model list did not load in defaults modal');
  const gptFilter = await cdp.eval(`(() => { const sel = document.querySelector('#defCodexModel'); const opts = sel ? [...sel.options].map((o) => o.textContent) : []; return { ok: opts.some((t) => /GPT-6/.test(t)) && !opts.some((t) => /GPT-5/i.test(t)), opts }; })()`);
  if (!gptFilter.ok) throw new Error('Codex model list still shows pre-6 models: ' + JSON.stringify(gptFilter));
  await cdp.eval(`document.querySelector('[data-action="modal-close"]').click()`);

  const fit = await cdp.eval(`(() => {
    const app = document.querySelector('#app'); const chat = document.querySelector('#chatScroll'); const main = document.querySelector('.main');
    return { appWidth: app.clientWidth, mainWidth: main.clientWidth, chatWidth: chat.clientWidth, appOverflow: app.scrollWidth > app.clientWidth + 1, chatOverflow: chat.scrollWidth > chat.clientWidth + 1, docOverflow: document.documentElement.scrollWidth > innerWidth + 1 };
  })()`);
  if (fit.appOverflow || fit.chatOverflow || fit.docOverflow || fit.mainWidth < fit.appWidth - 230 || fit.chatWidth < 800) throw new Error('horizontal overflow or collapsed main: ' + JSON.stringify(fit));
  const permUi = await cdp.eval(`(() => { const c = document.querySelector('#permChip'); const n = document.querySelector('#permName'); return { label: n?.textContent || '', visible: !!c && getComputedStyle(c).display !== 'none' }; })()`);
  if (!permUi.visible || permUi.label !== '工作区内修改') throw new Error('permission chip wrong: ' + JSON.stringify(permUi));
  const gateUi = await cdp.eval(`(() => { const b = document.querySelector('#dispatchGateBtn'); const l = document.querySelector('#dispatchGateLong'); return { visible: !!b && getComputedStyle(b).display !== 'none', text: l?.textContent || '', pressed: b?.getAttribute('aria-pressed') || '' }; })()`);
  if (!gateUi.visible || !/开启派单|派单已开启/.test(gateUi.text) || !['true', 'false'].includes(gateUi.pressed)) throw new Error('dispatch gate chip wrong: ' + JSON.stringify(gateUi));
  await cdp.eval(`document.querySelector('#permChip').click()`);
  const permMenuOpen = await cdp.waitFor(`!document.querySelector('#permMenu').hidden && /仅可查看/.test(document.querySelector('#permMenu').textContent) && /工作区内修改/.test(document.querySelector('#permMenu').textContent) && /完全权限/.test(document.querySelector('#permMenu').textContent)`);
  if (!permMenuOpen) throw new Error('permission menu did not open');
  const permRect = await cdp.eval(`(() => { const c = document.querySelector('#permChip').getBoundingClientRect(), m = document.querySelector('#permMenu').getBoundingClientRect(); return { chipTop: Math.round(c.top), chipLeft: Math.round(c.left), menuBottom: Math.round(m.bottom), menuLeft: Math.round(m.left), menuRight: Math.round(m.right), menuTop: Math.round(m.top), vw: window.innerWidth, vh: window.innerHeight }; })()`);
  const permGap = permRect.chipTop - permRect.menuBottom;
  if (permGap < 4 || permGap > 14 || permRect.menuLeft < 7 || permRect.menuRight > permRect.vw - 7 || Math.abs(permRect.menuLeft - permRect.chipLeft) > 8) throw new Error('permission menu not anchored above chip: ' + JSON.stringify(permRect));
  await cdp.eval(`document.body.click()`);

  await cdp.send('Page.navigate', { url: new URL('?conversation_id=ui-console-selftest', base).toString() });
  await cdp.waitFor(`!!document.querySelector('#btnDsh') && !!document.querySelector('.conv-item')`, 10000);
  const gateArmed = await cdp.eval(`(async () => { const r = await fetch('/api/dispatch-gate', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Monitor-Action': 'dispatch_gate' }, body: JSON.stringify({ conversation_id: 'ui-console-selftest', enabled: true }) }); const d = await r.json(); return r.ok && d.dispatch_enabled === true; })()`);
  if (!gateArmed) throw new Error('could not arm dispatch gate for UI smoke');
  await cdp.eval(`document.querySelector('#btnDsh').click()`);
  const dsh = await cdp.waitFor(`document.querySelector('#app').classList.contains('exec-dsh') && /DeepSeek/.test(document.querySelector('#modelName').textContent)`);
  if (!dsh) throw new Error('DSH view did not render');
  const dshCheck = await cdp.eval(`(() => { const t = document.querySelector('#teamChip'); return { teamVisible: t && getComputedStyle(t).display !== 'none', speedHidden: getComputedStyle(document.querySelector('#speedChip')).display === 'none' }; })()`);
  if (!dshCheck.teamVisible || !dshCheck.speedHidden) throw new Error('DSH controls wrong: ' + JSON.stringify(dshCheck));

  const narrowChecks = [];
  for (const width of [900, 680, 480, 320]) {
    await cdp.send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: false });
    await sleep(300);
    const narrow = await cdp.eval(`(() => { const app = document.querySelector('#app'); const main = document.querySelector('.main'); const chat = document.querySelector('#chatScroll'); const composer = document.querySelector('.composer'); const rect = composer.getBoundingClientRect(); return { width: innerWidth, appWidth: app.clientWidth, mainWidth: main.clientWidth, chatWidth: chat.clientWidth, chatOverflow: chat.scrollWidth > chat.clientWidth + 1, appOverflow: app.scrollWidth > app.clientWidth + 1, docOverflow: document.documentElement.scrollWidth > innerWidth + 1, railToggleVisible: getComputedStyle(document.querySelector('#railToggleBtn')).display !== 'none', composerBottom: Math.round(rect.bottom), composerVisible: rect.bottom <= innerHeight + 1 && rect.top >= 0 }; })()`);
    if (narrow.appOverflow || narrow.docOverflow || narrow.chatOverflow || !narrow.railToggleVisible || narrow.mainWidth < narrow.appWidth - 2 || !narrow.composerVisible || narrow.chatWidth < width - 20) throw new Error('narrow layout failed: ' + JSON.stringify(narrow));
    narrowChecks.push(narrow);
    if (width >= 680) {
      await cdp.eval(`document.querySelector('#railToggleBtn').click()`);
      await sleep(350);
      const railLayout = await cdp.eval(`(() => { const app = document.querySelector('#app'), rail = document.querySelector('.rail'), main = document.querySelector('.main'), chat = document.querySelector('#chatScroll'); const rr = rail.getBoundingClientRect(), mr = main.getBoundingClientRect(); return { railVisible: rr.width > 100 && getComputedStyle(rail).visibility !== 'hidden', railRight: Math.round(rr.right), mainLeft: Math.round(mr.left), appOverflow: app.scrollWidth > app.clientWidth + 1, chatOverflow: chat.scrollWidth > chat.clientWidth + 1 }; })()`);
      if (!railLayout.railVisible || railLayout.mainLeft < railLayout.railRight - 1 || railLayout.appOverflow || railLayout.chatOverflow) throw new Error('rail should push content aside: ' + JSON.stringify({ width, railLayout }));
      await cdp.eval(`document.querySelector('#railCollapseBtn')?.click()`);
      await sleep(300);
    }
  }
  const narrow = narrowChecks[0];
  await cdp.eval(`(async () => { await fetch('/api/dispatch-gate', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Monitor-Action': 'dispatch_gate' }, body: JSON.stringify({ conversation_id: 'ui-console-selftest', enabled: false }) }); return true; })()`);

  if (cdp.errors.length) throw new Error('console errors: ' + cdp.errors.join(' | '));
  console.log(JSON.stringify({ ok: true, routeDsh, permUi: permUi.label, gateUi: gateUi.text, ctxMenu, groupCtx, sidebar, summary, fit, dshCheck, gptFilter: gptFilter.ok, narrow, narrowChecks }, null, 2));
} catch (err) {
  console.error('UI_SMOKE_FAILED:', err.message);
  if (cdp?.errors?.length) console.error('Console errors:', cdp.errors);
  process.exitCode = 1;
} finally {
  try { cdp?.ws.close(); } catch {}
  try { chrome.kill(); } catch {}
  await sleep(200);
  try { rmSync(profile, { recursive: true, force: true }); } catch {}
}
