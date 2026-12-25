import fs from 'node:fs'
import path from 'node:path'
import plugin from '../../lib/plugins/plugin.js'
import { classifyError, makeEvent, parseCookie, publishEvent } from './miao-core.js'

const INSTALLED = Symbol.for('gsmiao-sync.miao.hooks.v1')

async function resolveMysContext(e = {}, uid = '') {
  const raw = String(e?.ck || e?.cookie || '')
  let ltuid = parseCookie(raw).ltuid || parseCookie(raw).account_id || ''
  if (!ltuid && e?.user_id) {
    try {
      const NoteUser = (await import('../genshin/model/mys/NoteUser.js')).default
      const user = await NoteUser.create(e)
      const mys = user?.getMysUser?.('gs') || Object.values(user?.mysUsers || {}).find(Boolean)
      ltuid = String(mys?.ltuid || '')
      if (mys?.hasUid?.(String(uid), 'gs')) uid = String(uid)
    } catch {}
  }
  return { qq: String(e?.user_id || ''), ltuid: String(ltuid || ''), uid: String(uid || '') }
}

async function emit(ctx, kind, result = 'success', detailCode = '') {
  try {
    if (!/^[1-9][0-9]{4,14}$/.test(ctx.qq) || !/^[0-9]+$/.test(ctx.ltuid)) return
    const ev = makeEvent({ kind, qq: ctx.qq, ltuid: ctx.ltuid, uid: ctx.uid, result, detailCode, nonce: `${Date.now()}:${Math.random()}` })
    publishEvent(ev, process.cwd())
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
        const hasSkYaml = qq && fs.existsSync(path.join(process.cwd(), 'plugins', 'xiaoyao-cvs-plugin', 'data', 'yaml', `${qq}.yaml`))
        if (hasSkYaml && ck) {
          const fields = parseCookie(ck); const ltuid = fields.ltuid || fields.account_id || ''
          if (ltuid) await emit({ qq, ltuid, uid: String(this?.e?.uid || '') }, 'mys_login_success')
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
            const ctx = await resolveMysContext(this?.e, this?.uid)
            await emit(ctx, 'panel_refresh_success')
          }
          return ret
        } catch (err) {
          const result = classifyError(err)
          if (result === 'auth_failed') {
            const ctx = await resolveMysContext(this?.e, this?.uid)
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
    const dir = path.join(process.cwd(), 'data', 'gsmiao-sync', 'events')
    let count = 0
    try { count = fs.readdirSync(dir).filter(x => x.endsWith('.json')).length } catch {}
    await this.reply(`GsMiaoSync Miao 伴随端已加载；待处理事件 ${count} 条。`)
  }
}
