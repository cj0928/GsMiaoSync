import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { classifyError, eventId, makeEvent, parseCookie, publishEvent, spoolRoot } from '../miao-core.js'

test('cookie parser preserves equals and ignores duplicates', () => {
  assert.deepEqual(parseCookie(' ltuid=42; bad; cookie_token_v2=a==b; ltuid=99'), { ltuid: '42', cookie_token_v2: 'a==b' })
})

test('only explicit authentication errors are classified as auth failures', () => {
  assert.equal(classifyError(new Error('retcode=-100 登录失效')), 'auth_failed')
  assert.equal(classifyError(new Error('timeout 429')), 'other_failed')
  assert.equal(classifyError(new Error('请求超时，请稍后再试')), 'other_failed')
})

test('event shape contains no credential and validates identity', () => {
  const ev = makeEvent({ kind: 'panel_refresh_success', qq: '123456789', ltuid: '42', uid: '100000001', nonce: 'x' })
  assert.equal(ev.event_id, eventId('panel_refresh_success', 'miao', '123456789', '42', 'x'))
  assert.equal('stoken' in ev || 'ck' in ev, false)
  assert.throws(() => makeEvent({ kind: 'panel_refresh_auth_failed', qq: '123456789', ltuid: '42', result: 'other_failed' }))
  assert.throws(() => makeEvent({ kind: 'made_up', qq: '123456789', ltuid: '42' }))
})

test('event spool is atomic and idempotent', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gsmiao-'))
  try {
    const ev = makeEvent({ kind: 'mys_login_success', qq: '123456789', ltuid: '42', nonce: 'fixed' })
    assert.equal(publishEvent(ev, root).written, true)
    assert.equal(publishEvent(ev, root).written, false)
    assert.equal(fs.existsSync(path.join(spoolRoot(root), `${ev.event_id}.json`)), true)
    assert.equal(fs.readdirSync(spoolRoot(root)).length, 1)
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})
