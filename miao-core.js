import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'

export const EVENT_KINDS = new Set(['mys_login_success', 'panel_refresh_success', 'panel_refresh_auth_failed'])

export function classifyError(error) {
  const text = String(error?.message || error || '')
  return /(-100|登录失效|登录过期|请重新登录|cookie已经失效|cookie已失效|stoken失效|stoken已失效|invalid.*cookie|invalid.*token)/i.test(text)
    ? 'auth_failed' : 'other_failed'
}

export function eventId(kind, source, qq, ltuid, nonce = '') {
  return crypto.createHash('sha256').update([kind, source, String(qq), String(ltuid), String(nonce)].join('\0')).digest('hex').slice(0, 24)
}

export function makeEvent({ kind, qq, ltuid, uid = '', result = 'success', detailCode = '', nonce = '' }) {
  if (!EVENT_KINDS.has(kind)) throw new Error('unsupported_event')
  if (!/^[1-9][0-9]{4,14}$/.test(String(qq)) || !/^[0-9]+$/.test(String(ltuid))) throw new Error('bad_identity')
  if (result !== 'success' && result !== 'auth_failed' && result !== 'other_failed') throw new Error('bad_result')
  if (kind === 'panel_refresh_auth_failed' && result !== 'auth_failed') throw new Error('bad_failure_result')
  return {
    event_id: eventId(kind, 'miao', qq, ltuid, nonce || Date.now()),
    kind, source: 'miao', qq: String(qq), ltuid: String(ltuid), uid: String(uid || ''),
    result, at: Date.now() / 1000, detail_code: String(detailCode || ''),
  }
}

export function spoolRoot(miaoRoot = process.cwd()) {
  return path.join(miaoRoot, 'data', 'gsmiao-sync', 'events')
}

export function publishEvent(event, miaoRoot = process.cwd()) {
  const dir = spoolRoot(miaoRoot); fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
  const target = path.join(dir, `${event.event_id}.json`)
  if (fs.existsSync(target)) return { written: false, path: target }
  const tmp = path.join(dir, `.${event.event_id}.${process.pid}.tmp`)
  fs.writeFileSync(tmp, JSON.stringify(event, null, 2), { encoding: 'utf8', mode: 0o600 })
  fs.renameSync(tmp, target)
  return { written: true, path: target }
}

export function parseCookie(raw) {
  const out = {}
  for (const part of String(raw || '').replace(/\r|\n/g, ';').split(';')) {
    const i = part.indexOf('='); if (i < 1) continue
    const k = part.slice(0, i).trim(), v = part.slice(i + 1).trim(); if (k && v && !out[k]) out[k] = v
  }
  return out
}
