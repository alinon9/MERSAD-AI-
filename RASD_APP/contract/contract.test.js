// Tests for the bridge contract. Run from the repo root with: node --test RASD_APP/contract/
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createReceiver, MAX_FRAME_BYTES } = require('./reference_receiver.js');

// a test value only, not a real token
const TOKEN = 'contract-test-token-0001';
const JPEG = Buffer.concat([Buffer.from([0xff, 0xd8, 0xff, 0xe0]), Buffer.alloc(200, 7)]);
const sample = JSON.parse(fs.readFileSync(path.join(__dirname, 'examples', 'sample_alert.json'), 'utf8'));

let rx;
let base;

before(async () => {
  rx = createReceiver({
    token: TOKEN,
    alerts: [
      { ...sample, alert_id: 9001 },
      { ...sample, alert_id: 9002, plate: '12345', read_confirmed: false },
      { ...sample, alert_id: 9003, plate: '777', read_confirmed: null },
    ],
  });
  await new Promise((resolve) => rx.server.listen(0, '127.0.0.1', resolve));
  base = `http://127.0.0.1:${rx.server.address().port}`;
});

after(() => new Promise((resolve) => rx.server.close(resolve)));

async function call(urlPath, { method = 'GET', headers = {}, body } = {}) {
  const res = await fetch(base + urlPath, { method, headers, body });
  const text = await res.text();
  return { status: res.status, body: text ? JSON.parse(text) : null };
}

function postFrame(query, { token = TOKEN, type = 'image/jpeg', body = JPEG } = {}) {
  const headers = { 'Content-Type': type };
  if (token !== null) headers['X-Mersad-Token'] = token;
  return call(`/api/mobile/frame${query}`, { method: 'POST', headers, body });
}

test('frame without a token is refused', async () => {
  const r = await postFrame('?camera=cam1&seq=1', { token: null });
  assert.equal(r.status, 401);
  assert.equal(r.body.ok, false);
});

test('token in the URL is not accepted', async () => {
  const r = await call(`/api/mobile/frame?camera=cam1&seq=1&token=${TOKEN}`, {
    method: 'POST',
    headers: { 'Content-Type': 'image/jpeg' },
    body: JPEG,
  });
  assert.equal(r.status, 401);
});

test('frame with a wrong token is refused', async () => {
  const r = await postFrame('?camera=cam1&seq=1', { token: 'not-the-token' });
  assert.equal(r.status, 401);
});

test('valid JPEG frame is accepted', async () => {
  const r = await postFrame('?camera=cam1&seq=5&t=1767258000000');
  assert.equal(r.status, 200);
  assert.equal(r.body.ok, true);
  assert.equal(r.body.bytes, JPEG.length);
  assert.equal(rx.latest('cam1').seq, 5);
});

test('frame that is not a JPEG is refused', async () => {
  const r = await postFrame('?camera=cam1&seq=6', { body: Buffer.from('hello world, not an image') });
  assert.equal(r.status, 400);
  assert.equal(r.body.error, 'not_jpeg');
});

test('wrong content type is refused', async () => {
  const r = await postFrame('?camera=cam1&seq=7', { type: 'text/plain' });
  assert.equal(r.status, 415);
});

test('frame over 8 MB is refused', async () => {
  const big = Buffer.alloc(MAX_FRAME_BYTES + 1);
  big[0] = 0xff; big[1] = 0xd8; big[2] = 0xff;
  const r = await postFrame('?camera=cam1&seq=8', { body: big });
  assert.equal(r.status, 413);
});

test('frame without a camera name is refused', async () => {
  const r = await postFrame('?seq=9');
  assert.equal(r.status, 400);
  assert.equal(r.body.error, 'camera');
});

test('alerts without a token are refused', async () => {
  const r = await call('/api/mobile/alerts?since=0');
  assert.equal(r.status, 401);
});

test('alerts with a bad since value are refused', async () => {
  const r = await call('/api/mobile/alerts?since=abc', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.equal(r.status, 400);
  assert.equal(r.body.error, 'since');
});

test('alerts return only ids above since, oldest first, with max_id', async () => {
  const all = await call('/api/mobile/alerts?since=0&limit=50', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.equal(all.status, 200);
  assert.equal(all.body.ok, true);
  assert.deepEqual(all.body.alerts.map((a) => a.alert_id), [9001, 9002, 9003]);
  assert.equal(all.body.max_id, 9003);

  const after9001 = await call('/api/mobile/alerts?since=9001', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.deepEqual(after9001.body.alerts.map((a) => a.alert_id), [9002, 9003]);

  const none = await call('/api/mobile/alerts?since=9003', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.deepEqual(none.body.alerts, []);
  assert.equal(none.body.max_id, 9003);
});

test('alerts page respects limit', async () => {
  const r = await call('/api/mobile/alerts?since=0&limit=1', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.deepEqual(r.body.alerts.map((a) => a.alert_id), [9001]);
  assert.equal(r.body.max_id, 9003);
});

test('unknown path is 404', async () => {
  const r = await call('/api/mobile/nothing', { headers: { 'X-Mersad-Token': TOKEN } });
  assert.equal(r.status, 404);
});

test('sample alert has every field of mersad.alert.v1', () => {
  assert.equal(sample.schema, 'mersad.alert.v1');
  for (const key of ['alert_id', 'time_iso', 'time_epoch', 'camera', 'alert_type', 'plate',
    'plate_confidence', 'read_confirmed', 'detail', 'image_file', 'image_url', 'repeat_count']) {
    assert.ok(key in sample, `missing ${key}`);
  }
  assert.equal(typeof sample.alert_id, 'number');
  assert.ok(sample.plate_confidence >= 0 && sample.plate_confidence <= 1);
  assert.ok(sample.read_confirmed === true || sample.read_confirmed === false || sample.read_confirmed === null);
});
