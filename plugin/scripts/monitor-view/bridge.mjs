import { control } from '../dsh-management.mjs';
import { catalog } from '../dsh-catalog.mjs';
import { watchSessions } from './sync.mjs';
import { createServer } from 'node:net';
import { createHmac, randomBytes, timingSafeEqual } from 'node:crypto';
import { mkdir, readFile, unlink, utimes } from 'node:fs/promises';
import { join } from 'node:path';
import { home, capabilities, installGuard, publish, runNative } from '../dsh-session.mjs';
import { BridgeLineReader } from './bridge-protocol.mjs';

export async function startBridge(ctx) {
  if (!ctx.on || !ctx.get?.('agents') || !ctx.get('agentPresets') || !ctx.get('workingDirectory')) return;
  installGuard(ctx);
  await watchSessions(ctx);
  await mkdir(home, { recursive: true, mode: 0o700 });
  const file = join(home, 'bridge.json'),
    key = randomBytes(32);
  const clients = new Set(),
    used = new Map();
  const sign = (data) => createHmac('sha256', key).update(data).digest('hex');
  const server = createServer((socket) => {
    clients.add(socket);
    const controller = new AbortController();
    socket.on('error', () => socket.destroy());
    socket.once('close', () => {
      clients.delete(socket);
      controller.abort();
    });
    socket.setTimeout(5000, () => socket.destroy());
    let nonce = '',
      handled = false;
    const reader = new BridgeLineReader();
    const pruneUsed = () => {
      const cutoff = Date.now() - 10 * 60 * 1000;
      for (const [key, stamp] of used) if (stamp < cutoff) used.delete(key);
      while (used.size >= 10000) used.delete(used.keys().next().value);
    };
    const send = (r) => {
      if (!socket.destroyed) socket.write(JSON.stringify(r) + '\n');
    };
    socket.on('data', function receive(data) {
      const lines = reader.push(data);
      if (reader.failed) return socket.destroy();
      for (const lineBuf of lines) {
        if (handled) return;
        if (!nonce) {
          const nonceLine = lineBuf.toString('utf8');
          if (!/^[a-f0-9]{32}$/.test(nonceLine)) return socket.destroy();
          pruneUsed();
          if (used.has(nonceLine)) return socket.destroy();
          nonce = nonceLine;
          if (!socket.destroyed) socket.write(sign('host:' + nonce) + '\n');
          continue;
        }
        handled = true;
        socket.off('data', receive);
        if (lineBuf.length <= 64) return socket.destroy();
        const signature = lineBuf.subarray(0, 64).toString('ascii');
        const raw = lineBuf.subarray(64).toString('utf8');
        if (!/^[a-f0-9]{64}$/.test(signature)) return socket.destroy();
        const expected = Buffer.from(sign(nonce + raw), 'hex');
        const actual = Buffer.from(signature, 'hex');
        if (actual.length !== expected.length || !timingSafeEqual(actual, expected)) return socket.destroy();
        if (used.has(nonce)) return socket.destroy();
        used.set(nonce, Date.now());
        let req;
        try {
          req = JSON.parse(raw);
        } catch {
          return socket.destroy();
        }
        socket.setTimeout(0);
        Promise.resolve()
          .then(() => {
            if (req.action === 'models') {
              return catalog({
                get: (key) => ctx.get(key),
                llm: ctx.get('llm'),
                agentDefaultModel: ctx.get('agentDefaultModel'),
              }).then((rows) => send({ type: 'models', rows }));
            }
            if (['sessions', 'read', 'inspect', 'workspace'].includes(req.action)) {
              return control(ctx, req, controller.signal).then((data) => send({ type: 'result', data }));
            }
            return runNative(ctx, req, send, controller.signal);
          })
          .then(
            () => send({ type: 'closed', ok: true }),
            (e) => {
              send({ type: 'error', message: String(e) });
              send({ type: 'closed', ok: false });
            },
          )
          .finally(() => socket.end());
      }
    });
  });
  const caps = await capabilities(ctx);
  await new Promise((resolve, reject) => server.once('error', reject).listen(0, '127.0.0.1', resolve));
  const info = { ...caps, port: server.address().port, key: key.toString('hex') };
  const mine = async () => JSON.parse(await readFile(file, 'utf8')).key === info.key;
  let timer;
  ctx.effect(() => async () => {
    clearInterval(timer);
    for (const socket of clients) socket.destroy();
    server.close();
    if (await mine().catch(() => false)) await unlink(file).catch(() => {});
  });
  await publish(file, info);
  timer = setInterval(async () => {
    if (await mine().catch(() => false)) await utimes(file, new Date(), new Date()).catch(() => {});
  }, 4000);
  timer.unref();
}
