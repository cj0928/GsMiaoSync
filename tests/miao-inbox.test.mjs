import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { processInbox, prepareSkYaml, updateSkYaml } from '../miao-inbox.js'

const directive = (overrides = {}) => ({ directive_id: 'b'.repeat(24), kind: 'apply_credential', qq: '123456789', ltuid: '42', ck: 'v2_c', sk_fields: { stuid: '42', stoken: 'v2_s', ltoken: 'v2_l', mid: 'm' }, uids: {}, ...overrides })

test('failed directive is removed from inbox and creates no recursive failed files', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gsmiao-inbox-'))
  try {
    const inbox = path.join(root, 'data', 'gsmiao-sync', 'inbox'); fs.mkdirSync(inbox, { recursive: true })
    fs.writeFileSync(path.join(inbox, 'bad.json'), JSON.stringify(directive()))
    let r = await processInbox(root, async () => { throw new Error('native_failed') })
    assert.deepEqual(r, { processed: 0, failed: 1 })
    r = await processInbox(root, async () => { throw new Error('must_not_run_again') })
    assert.deepEqual(r, { processed: 0, failed: 0 })
    assert.deepEqual(fs.readdirSync(inbox).filter(x => x.endsWith('.json')), [])
    const diagnostics = fs.readdirSync(path.join(inbox, 'failed'))
    assert.deepEqual(diagnostics, ['bad.json.failed.json'])
    const text = fs.readFileSync(path.join(inbox, 'failed', diagnostics[0]), 'utf8')
    assert.equal(text.includes('v2_s') || text.includes('v2_c'), false)
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})

test('successful directive processed once', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gsmiao-inbox-'))
  try {
    const inbox = path.join(root, 'data', 'gsmiao-sync', 'inbox'); fs.mkdirSync(inbox, { recursive: true }); fs.writeFileSync(path.join(inbox, 'ok.json'), JSON.stringify(directive()))
    let calls = 0; const r = await processInbox(root, async d => { calls++; assert.equal(d.sk_fields.stoken, 'v2_s') })
    assert.deepEqual(r, { processed: 1, failed: 0 }); assert.equal(calls, 1); assert.deepEqual(fs.readdirSync(inbox), [])
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})

test('YAML preparation refuses ambiguous new UID without modifying file', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'gsmiao-yaml-')); const file = path.join(root, 'q.yaml')
  try {
    fs.writeFileSync(file, '1:\n  stuid: "99"\n  stoken: keep\n')
    assert.throws(() => prepareSkYaml(file, directive({ uids: { gs: ['1'] } })), /ambiguous_yaml_uid_owner/)
    const prepared = prepareSkYaml(file, directive({ uids: { gs: ['2'] } })); assert.ok(prepared.content.includes('stoken: v2_s'))
    updateSkYaml(file, directive({ uids: { gs: ['2'] } })); assert.ok(fs.readFileSync(file, 'utf8').includes('keep'))
  } finally { fs.rmSync(root, { recursive: true, force: true }) }
})
