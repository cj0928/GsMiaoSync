import fs from 'node:fs'
import path from 'node:path'
import crypto from 'node:crypto'
import { fileURLToPath } from 'node:url'
import plugin from '../../lib/plugins/plugin.js'
import { classifyError, makeEvent, parseCookie, publishEvent } from './miao-core.js'
import { commitSkYaml, prepareSkYaml, processInbox } from './miao-inbox.js'

const INSTALLED = Symbol.for('gsmiao-sync.miao.hooks.v1')
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
let inboxTimer = null
let inboxRunning = false

async function applyNativeDirective(d) {
  // Validate/render YAML ownership before touching Miao's database.
  const preparedYaml = prepareSkYaml(path.join(ROOT, 'plugins', 'xiaoyao-cvs-plugin', 'data', 'yaml', `${d.qq}.yaml`), d)
  const NoteUser = (await import('../genshin/model/mys/NoteUser.js')).default
  const MysUser = (await import('../genshin/model/mys/MysUser.js')).default
  const e = { user_id: d.qq }
  const user = await NoteUser.create(e)
  const mys = await MysUser.create(d.ltuid)
  if (!mys) throw new Error('mys_user_unavailable')
  mys.setCkData({ ck: d.ck, type: 'mys', device: d.device || mys.device })
  for (const [game, uids] of Object.entries(d.uids || {})) for (const uid of uids || []) mys.addUid(uid, game)
  await mys.save()
  await user.addMysUser(mys)
  try { await mys.initCache?.() } catch {}
  await user.save()
  commitSkYaml(preparedYaml)
}

function startInboxWatcher() {
  if (inboxTimer) return
  inboxTimer = setInterval(() => {
    if (inboxRunning) return
    inboxRunning = true
    processInbox(ROOT, applyNativeDirective).catch(() => {}).finally(() => { inboxRunning = false })
  }, 3000)
  inboxTimer.unref?.()
}

async function resolveMysContext(e = {}, uid = '', game = 'gs') {
  const raw = String(e?.ck || e?.cookie || '')
  const rawFields = parseCookie(raw)
  let ltuid = rawFields.ltuid || rawFields.account_id || rawFields.ltuid_v2 || rawFields.account_id_v2 || ''
  if (!ltuid && e?.user_id) {
    try {
      const NoteUser = (await import('../genshin/model/mys/NoteUser.js')).default
      const user = await NoteUser.create(e)
      const g = ['gs', 'sr', 'zzz'].includes(game) ? game : 'gs'
      const matching = Object.values(user?.mysUsers || {}).filter(m => m?.ck && (!uid || m?.hasUid?.(String(uid), g)))
      if (matching.length !== 1) return { qq: String(e?.user_id || ''), ltuid: '', uid: String(uid || '') }
      ltuid = String(matching[0]?.ltuid || '')
    } catch {}
  }
  return { qq: String(e?.user_id || ''), ltuid: String(ltuid || ''), uid: String(uid || '') }
}

async function emit(ctx, kind, result = 'success', detailCode = '', nonce = '') {
  try {
    if (!/^[1-9][0-9]{4,14}$/.test(ctx.qq) || !/^[0-9]+$/.test(ctx.ltuid)) return
    const ev = makeEvent({ kind, qq: ctx.qq, ltuid: ctx.ltuid, uid: ctx.uid, result, detailCode, nonce: nonce || `${Date.now()}:${Math.random()}` })
    publishEvent(ev, ROOT)
  } catch { /* event failure must never break native bot behavior */ }
}

export async function installNativeHooks() {
  if (globalThis[INSTALLED]) return false
  globalThis[INSTALLED] = true

  try {
    const { default: User } = await import('../genshin/model/user.js')
    const originalBing = User.prototype.bing
    if (typeof originalBing === 'function') {
      User.prototype.bing = async function (...args) {
        const ret = await originalBing.apply(this, args)
        const qq = String(this?.e?.user_id || '')
        const ck = String(this?.e?.ck || this?.ck || '')
        const hasSkYaml = qq && fs.existsSync(path.join(ROOT, 'plugins', 'xiaoyao-cvs-plugin', 'data', 'yaml', `${qq}.yaml`))
        if (hasSkYaml && ck) {
          const fields = parseCookie(ck); const ltuid = fields.ltuid || fields.account_id || fields.ltuid_v2 || fields.account_id_v2 || ''
          let saved = false
          try {
            const NoteUser = (await import('../genshin/model/mys/NoteUser.js')).default
            const user = await NoteUser.create({ user_id: qq, isPrivate: true })
            const mys = Object.values(user?.mysUsers || {}).find(m => String(m?.ltuid) === String(ltuid) && m?.ck)
            if (mys) {
              const stored = parseCookie(mys.ck)
              const rawToken = fields.cookie_token_v2 || fields.cookie_token || ''
              const storedToken = stored.cookie_token_v2 || stored.cookie_token || ''
              saved = Boolean(rawToken && rawToken === storedToken)
            }
          } catch {}
          if (ltuid && saved) {
            const nonce = crypto.createHash('sha256').update(ck).digest('hex').slice(0, 24)
            await emit({ qq, ltuid, uid: String(this?.e?.uid || '') }, 'mys_login_success', 'success', '', nonce)
          }
        }
        return ret
      }
    }
  } catch { /* genshin plugin absent: companion stays dormant */ }

  try {
    const { Player } = await import('#miao.models')
    const originalRefresh = Player.prototype.refreshProfile
    if (typeof originalRefresh === 'function') {
      Player.prototype.refreshProfile = async function (...args) {
        try {
          const ret = await originalRefresh.apply(this, args)
          if (ret) {
            const ctx = await resolveMysContext(this?.e, this?.uid, this?.game || 'gs')
            await emit(ctx, 'panel_refresh_success', 'success', '', `${ctx.qq}:${ctx.ltuid}:${ctx.uid}:${Math.floor(Date.now() / 60000)}`)
          }
          return ret
        } catch (err) {
          const result = classifyError(err)
          if (result === 'auth_failed') {
            const ctx = await resolveMysContext(this?.e, this?.uid, this?.game || 'gs')
            await emit(ctx, 'panel_refresh_auth_failed', result, String(err?.message || '').slice(0, 80))
          }
          throw err
        }
      }
    }
  } catch { /* miao-plugin absent: login hook may still work */ }
  return true
}

await installNativeHooks()
startInboxWatcher()

export class GsMiaoSyncMiao extends plugin {
  constructor() {
    super({
      name: 'GsMiaoSync-Miao',
      dsc: '向 GsMiaoSync 发送原生登录/面板刷新事件',
      event: 'message',
      priority: 5000,
      rule: [{ reg: '^#?gsmiao状态$', fnc: 'status', log: false }],
    })
  }

  async status() {
    if (!this.e?.isMaster) return this.reply('仅主人可以查看 GsMiaoSync 状态。')
    const dir = path.join(ROOT, 'data', 'gsmiao-sync', 'events')
    let count = 0
    try { count = fs.readdirSync(dir).filter(x => x.endsWith('.json')).length } catch {}
    await this.reply(`GsMiaoSync Miao 伴随端已加载；待处理事件 ${count} 条。`)
  }
}
