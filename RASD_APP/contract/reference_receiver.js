// Reference receiver for the Rasd-to-Murssad bridge contract (see MURSSAD_BRIDGE_SPEC_AR.md).
// Zero dependencies, in memory only. Used by contract.test.js, and as a model for the Murssad side.
// Run it standalone with the token in an environment variable, never in this file:
//   MERSAD_BRIDGE_TOKEN=... PORT=8000 node reference_receiver.js
'use strict';

const http = require('node:http');
const crypto = require('node:crypto');

const MAX_FRAME_BYTES = 8 * 1024 * 1024;
const MAX_LIMIT = 200;

function tokenOk(req, token) {
  // the token is read from the header only; a token in the URL is ignored on purpose
  const got = req.headers['x-mersad-token'];
  if (typeof got !== 'string' || got.length === 0 || !token) return false;
  const a = Buffer.from(got, 'utf8');
  const b = Buffer.from(token, 'utf8');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

function sendJson(res, status, obj, extraHeaders = {}) {
  const body = JSON.stringify(obj);
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(body),
    ...extraHeaders,
  });
  res.end(body);
}

function isJpeg(buf) {
  return buf.length >= 3 && buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff;
}

function createReceiver({ token, alerts = [] } = {}) {
  const store = { alerts: alerts.slice(), latest: new Map() };

  function handleFrame(req, res, url) {
    if (!tokenOk(req, token)) {
      req.resume();
      return sendJson(res, 401, { ok: false, error: 'bad_token' });
    }
    const type = String(req.headers['content-type'] || '').split(';')[0].trim().toLowerCase();
    if (type !== 'image/jpeg') {
      req.resume();
      return sendJson(res, 415, { ok: false, error: 'content_type' });
    }
    const camera = url.searchParams.get('camera');
    if (!camera || camera.length > 64) {
      req.resume();
      return sendJson(res, 400, { ok: false, error: 'camera' });
    }
    const seq = url.searchParams.get('seq');
    if (seq !== null && !/^\d{1,15}$/.test(seq)) {
      req.resume();
      return sendJson(res, 400, { ok: false, error: 'seq' });
    }

    // too big: keep reading (so the sender sees the answer), but store nothing
    const declared = Number(req.headers['content-length']);
    let tooBig = Number.isFinite(declared) && declared > MAX_FRAME_BYTES;
    const chunks = [];
    let total = 0;
    req.on('data', (c) => {
      total += c.length;
      if (total > MAX_FRAME_BYTES) { tooBig = true; chunks.length = 0; return; }
      if (!tooBig) chunks.push(c);
    });
    req.on('error', () => {});
    req.on('end', () => {
      if (tooBig) return sendJson(res, 413, { ok: false, error: 'too_large' }, { Connection: 'close' });
      const buf = Buffer.concat(chunks);
      if (!isJpeg(buf)) return sendJson(res, 400, { ok: false, error: 'not_jpeg' });
      store.latest.set(camera, { seq: seq === null ? null : Number(seq), bytes: buf.length, at: Date.now() });
      return sendJson(res, 200, { ok: true, camera, bytes: buf.length });
    });
  }

  function handleAlerts(req, res, url) {
    if (!tokenOk(req, token)) return sendJson(res, 401, { ok: false, error: 'bad_token' });
    const sinceRaw = url.searchParams.get('since') ?? '0';
    if (!/^\d{1,15}$/.test(sinceRaw)) return sendJson(res, 400, { ok: false, error: 'since' });
    const since = Number(sinceRaw);
    const limit = Number(url.searchParams.get('limit') ?? 50);
    if (!Number.isInteger(limit) || limit < 1) return sendJson(res, 400, { ok: false, error: 'limit' });
    const list = store.alerts
      .filter((a) => a.alert_id > since)
      .sort((x, y) => x.alert_id - y.alert_id)
      .slice(0, Math.min(limit, MAX_LIMIT));
    // max_id is the newest id Murssad knows, even when it is not in this page
    const maxId = store.alerts.reduce((m, a) => Math.max(m, a.alert_id), 0);
    return sendJson(res, 200, { ok: true, alerts: list, max_id: maxId });
  }

  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://local');
    if (url.pathname === '/api/mobile/frame' && req.method === 'POST') return handleFrame(req, res, url);
    if (url.pathname === '/api/mobile/alerts' && req.method === 'GET') return handleAlerts(req, res, url);
    req.resume();
    return sendJson(res, 404, { ok: false, error: 'not_found' });
  });

  return {
    server,
    addAlert(alert) { store.alerts.push(alert); },
    latest(camera) { return store.latest.get(camera) || null; },
  };
}

module.exports = { createReceiver, MAX_FRAME_BYTES };

if (require.main === module) {
  const token = process.env.MERSAD_BRIDGE_TOKEN || '';
  if (!token) {
    console.error('Set MERSAD_BRIDGE_TOKEN in the environment first.');
    process.exit(1);
  }
  const port = Number(process.env.PORT || 8000);
  createReceiver({ token }).server.listen(port, () => {
    console.log(`listening on port ${port}`);
  });
}
