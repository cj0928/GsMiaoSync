import fs from 'node:fs'
import path from 'node:path'
import YAML from 'yaml'

export function validateDirective(d) {
  if (!d || d.kind !== 'apply_credential') throw new Error('unsupported_directive')
  if (!/^[0-9a-f]{16,64}$/.test(String(d.directive_id || ''))) throw new Error('bad_directive_id')
  if (!/^[1-9][0-9]{4,14}$/.test(String(d.qq)) || !/^[0-9]+$/.test(String(d.ltuid))) throw new Error('bad_identity')
  if (!d.ck || !d.sk_fields?.stoken || !d.sk_fields?.mid) throw new Error('incomplete_credential')
  return d
}

export function prepareSkYaml(file, directive) {
  let data = {}
  if (fs.existsSync(file)) {
    const parsed = YAML.parse(fs.readFileSync(file, 'utf8'))
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) data = parsed
  }
  const lt = String(directive.ltuid), sk = directive.sk_fields || {}
  let matched = false
  for (const [key, raw] of Object.entries(data)) {
    if (!raw || typeof raw !== 'object') continue
    const owner = String(raw.stuid || raw.stuid_v2 || raw.account_id || '')
    if (owner !== lt) continue
    matched = true
    for (const name of ['stuid', 'stoken', 'ltoken', 'mid']) if (sk[name]) raw[name] = String(sk[name])
    raw.userId = String(directive.qq); raw.is_sign = true
  }
  if (!matched) {
    const hint = ['zzz', 'sr', 'gs'].flatMap(g => directive.uids?.[g] || []).find(uid => !(uid in data))
    if (!hint) throw new Error('ambiguous_yaml_uid_owner')
    data[hint] = { stuid: lt, stoken: String(sk.stoken), ltoken: String(sk.ltoken || ''), mid: String(sk.mid), uid: String(hint), userId: String(directive.qq), is_sign: true }
  }
  return { file, content: YAML.stringify(data) }
}

export function commitSkYaml(prepared) {
  fs.mkdirSync(path.dirname(prepared.file), { recursive: true })
  const tmp = `${prepared.file}.${process.pid}.${Date.now()}.tmp`
  fs.writeFileSync(tmp, prepared.content, { encoding: 'utf8', mode: 0o600 })
  fs.renameSync(tmp, prepared.file)
}

export function updateSkYaml(file, directive) {
  const prepared = prepareSkYaml(file, directive); commitSkYaml(prepared); return prepared
}

export async function processInbox(root, applyNative) {
  const dir = path.join(root, 'data', 'gsmiao-sync', 'inbox')
  if (!fs.existsSync(dir)) return { processed: 0, failed: 0 }
  const result = { processed: 0, failed: 0 }
  for (const staleName of fs.readdirSync(dir).filter(x => x.includes('.processing.'))) {
    const stale = path.join(dir, staleName), originalName = staleName.split('.processing.')[0], original = path.join(dir, originalName)
    try { if (Date.now() - fs.statSync(stale).mtimeMs > 300000 && !fs.existsSync(original)) fs.renameSync(stale, original); else if (Date.now() - fs.statSync(stale).mtimeMs > 300000) fs.unlinkSync(stale) } catch {}
  }
  for (const name of fs.readdirSync(dir).filter(x => x.endsWith('.json') && !x.endsWith('.failed.json'))) {
    const src = path.join(dir, name), work = `${src}.processing.${process.pid}`
    try { fs.renameSync(src, work) } catch { continue }
    try {
      const directive = validateDirective(JSON.parse(fs.readFileSync(work, 'utf8')))
      await applyNative(directive)
      fs.unlinkSync(work); result.processed++
    } catch (err) {
      // Never retain plaintext CK/SK in a failed diagnostic. Delete the private handoff immediately.
      let id = '', qq = '', ltuid = ''
      try { const d = JSON.parse(fs.readFileSync(work, 'utf8')); id = String(d.directive_id || ''); qq = String(d.qq || ''); ltuid = String(d.ltuid || '') } catch {}
      const failedDir = path.join(dir, 'failed'); fs.mkdirSync(failedDir, { recursive: true, mode: 0o700 })
      const failed = path.join(failedDir, `${name}.failed.json`)
      try { fs.writeFileSync(failed, JSON.stringify({ directive_id: id, qq, ltuid, error: String(err?.message || err).slice(0, 80), at: new Date().toISOString() }, null, 2), { encoding: 'utf8', mode: 0o600 }) } catch {}
      finally { try { fs.unlinkSync(work) } catch {} }
      result.failed++
    }
  }
  return result
}
