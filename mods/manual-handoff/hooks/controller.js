import { FORMAT, FILE_BYTES, bytes, digest, inspectMessages, sourceParts, forkPrompt, cleanAnswer, handoffDocument, startText } from './content.js'
import { archiveRoot, newDirectory, writeNew, remember, restore } from './storage.js'

// Engine rule: `$` is never stored, bound or handed to a method. It may only be
// passed to a function declared at the top level of a module file (or imported
// from one by name). So the controller is split in two:
//   - `createController()` returns plain state plus methods that never touch `$`;
//   - every step that needs `$` is a top-level function taking `($, ctl, ...)`.
// A display redraw is requested by whoever holds `$` at that moment (`change`).

// AgentStatus values that can no longer change the transcript or files.
// `pending`, `running` and `waiting` (and anything unknown) block a handoff.
const SETTLED = new Set(['completed', 'failed', 'killed', 'idle'])
const reason = error => error instanceof Error ? error.message : String(error)
const EMPTY = { phase: 'idle', stage: '', note: '', record: null, sourceDirectory: '' }

export function createController(options = {}) {
  const ctl = {
    options,
    current: EMPTY,
    active: null,
    revision: 0,
    mainRunning: false,
    scope: null,
    get: () => ctl.current,
    isBusy: () => !!ctl.active,
    invalidate(message, clear = false) {
      ctl.revision++
      if (ctl.active) ctl.active.invalid = message
      if (ctl.current.record) update(ctl, { note: message, record: { ...ctl.current.record, restored: true } })
      if (clear) update(ctl, EMPTY)
    },
    turnStarted() { ctl.mainRunning = true; ctl.invalidate('생성 시점 이후 작업이 진행되었습니다. 현재 상태와 다시 비교하세요.') },
    turnFinished() { ctl.mainRunning = false },
    endSession() { ctl.mainRunning = false; ctl.scope = null; ctl.invalidate('세션이 전환되거나 종료되었습니다.', true) },
    cancel() {
      if (!ctl.active) return false
      ctl.active.invalid = '인계 생성을 취소했습니다.'
      update(ctl, { stage: '취소 요청됨', note: '전송된 fork 요청은 호스트에서 종료될 때까지 사용량이 발생할 수 있습니다.' })
      return true
    },
  }
  return ctl
}

function update(ctl, patch) { ctl.current = { ...ctl.current, ...patch } }

// State change made while `$` is in hand: also ask every drawing of this plugin
// to redraw. A failed redraw is a display problem, never a storage failure.
function change($, ctl, patch) {
  update(ctl, patch)
  try { $.ui.invalidate('ui.render') } catch { /* display only */ }
}

function checkpoint(ctl, job) {
  if (job !== ctl.active || job.invalid || job.signal?.aborted || job.revision !== ctl.revision) {
    throw new Error(job.invalid || '취소되었거나 생성 도중 작업 상태가 변경되었습니다.')
  }
}

async function idleAgents($) {
  // Fail closed: an unavailable or malformed status list is not "no agents".
  let agents
  try { agents = await $.agent.list() } catch (error) {
    throw new Error('에이전트 상태를 확인하지 못해 안전한 인계 시점을 확인하지 못했습니다: ' + reason(error))
  }
  if (!Array.isArray(agents)) throw new Error('에이전트 상태를 확인하지 못했습니다.')
  if (agents.some(agent => !SETTLED.has(agent?.status))) {
    throw new Error('실행 중이거나 상태를 확인할 수 없는 서브에이전트가 있습니다. 작업이 끝난 뒤 /handoff를 실행하세요.')
  }
}

async function consistent($, ctl, job) {
  checkpoint(ctl, job)
  if (await $.session.id() !== job.sessionId || await $.session.cwd() !== job.cwd) throw new Error('대상 세션이나 작업 폴더가 바뀌었습니다.')
  const now = await $.session.messages()
  if (await digest(JSON.stringify(now)) !== job.snapshotHash) throw new Error('자료 확보 이후 대화가 변경되었습니다. 원문은 남기고 완료 처리를 중단했습니다.')
  await idleAgents($)
  checkpoint(ctl, job)
}

async function stillHere($, ctl, version, sessionId, cwd) {
  return !ctl.active && version === ctl.revision && await $.session.id() === sessionId && await $.session.cwd() === cwd
}

export async function load($, ctl) {
  if (ctl.active) return ctl.current
  const version = ctl.revision
  let sessionId, cwd
  try {
    sessionId = await $.session.id(); cwd = await $.session.cwd()
    if (!await stillHere($, ctl, version, sessionId, cwd)) return ctl.current
    // A host can move directories without a session.end event. Never offer a
    // different project's in-memory result merely because its ID did not change.
    if (ctl.scope && (ctl.scope.sessionId !== sessionId || ctl.scope.cwd !== cwd)) change($, ctl, EMPTY)
    ctl.scope = { sessionId, cwd }
    const now = ctl.current
    if (now.record || now.phase === 'failed' || now.phase === 'unsaved') return now
    const root = await archiveRoot($, ctl.options.archiveDir || '', cwd)
    const record = await restore($, root, sessionId, cwd)
    if (!await stillHere($, ctl, version, sessionId, cwd)) return ctl.current
    if (record) change($, ctl, { phase: 'ready', stage: '저장된 인계 자료', record, sourceDirectory: record.directory, note: '저장된 과거 결과입니다. 이후 변경 여부는 새로 확인해야 합니다.' })
    else change($, ctl, { note: '이 세션에 저장된 인계문이 없습니다. /handoff로 생성하세요.' })
  } catch (error) {
    if (version === ctl.revision && !ctl.active) change($, ctl, { note: '저장된 결과를 확인하지 못했습니다: ' + reason(error) })
  }
  return ctl.current
}

export async function generate($, ctl, focus = '', signal) {
  if (ctl.active) { change($, ctl, { note: '이미 인계문을 만드는 중입니다. 중복 호출하지 않았습니다.' }); return ctl.current }
  if (ctl.mainRunning) { change($, ctl, { note: '주 작업이 끝난 뒤 /handoff를 실행하세요.' }); return ctl.current }
  const job = { signal, revision: ctl.revision, invalid: '', sessionId: '', cwd: '', snapshotHash: '' }
  ctl.active = job
  let body = '', record = null
  change($, ctl, { phase: 'working', stage: '자료 확인 중', note: '', record: null, sourceDirectory: '' })
  try {
    checkpoint(ctl, job)
    job.sessionId = await $.session.id(); job.cwd = await $.session.cwd()
    ctl.scope = { sessionId: job.sessionId, cwd: job.cwd }
    await idleAgents($); checkpoint(ctl, job)
    const messages = await $.session.messages()
    const snapshot = inspectMessages(messages)
    if (!messages.length) throw new Error('인계할 대화가 없습니다. 실제 작업을 한 뒤 실행하세요.')
    job.snapshotHash = await digest(JSON.stringify(messages))
    const root = await archiveRoot($, ctl.options.archiveDir || '', job.cwd)
    const capturedAt = new Date().toISOString()
    const hostModel = await $.session.model().catch(() => '')
    const capture = { sessionId: job.sessionId, cwd: job.cwd, capturedAt, focus, hostModel, coverage: snapshot.coverage, facts: snapshot.facts }
    const directory = await newDirectory($, root, job.sessionId, capturedAt)
    checkpoint(ctl, job)
    change($, ctl, { stage: '원문 선저장·읽기 확인 중', sourceDirectory: directory })
    const parts = sourceParts(capture, snapshot.users), sources = []
    for (const part of parts) {
      checkpoint(ctl, job)
      sources.push(await writeNew($, directory + '/' + part.name, part.text))
    }
    await consistent($, ctl, job)
    const prompt = forkPrompt(capture, snapshot)
    if (bytes(prompt) > FILE_BYTES) throw new Error('fork 보조 입력이 너무 큽니다. 원문은 저장했으며 입력을 자르거나 추가 호출하지 않았습니다.')
    change($, ctl, { stage: '인계문 작성 중 — fork 1회' })
    const reply = await $.model.fork({ prompt }) // no model/effort change or retry
    checkpoint(ctl, job)
    const answer = cleanAnswer(reply)
    await consistent($, ctl, job)
    body = handoffDocument(capture, answer, sources)
    record = { ...capture, format: FORMAT, directory, handoffPath: directory + '/handoff.md', manifestPath: directory + '/manifest.json',
      snapshotHash: job.snapshotHash, sources, body, verified: false, restored: false,
      usage: reply.usage || null, actualForkEffort: reply.effort || null }
    change($, ctl, { stage: '인계문 저장·읽기 확인 중', record })
    const handoff = await writeNew($, record.handoffPath, body)
    checkpoint(ctl, job)
    const { body: unusedBody, directory: unusedDir, manifestPath: unusedManifest, handoffPath: unusedPath, verified: unusedVerified, restored: unusedRestored, ...metadata } = record
    const manifest = { ...metadata, handoff, status: 'saved-verified', accuracy: 'model-summary-not-independently-verified' }
    await writeNew($, record.manifestPath, JSON.stringify(manifest, null, 2) + '\n')
    await consistent($, ctl, job)
    record = { ...record, handoff, verified: true }
    // Last-result lookup failure must not erase a successfully verified bundle.
    let note = '파일 저장·읽기 일치를 확인했습니다. 요약 내용은 미리보기에서 검토하세요.'
    try { await remember($, record) } catch { note += ' 최근 결과 포인터 저장은 실패했으므로 파일 경로를 보관하세요.' }
    checkpoint(ctl, job)
    change($, ctl, { phase: 'ready', stage: '인계 자료 저장 완료', record, note })
  } catch (error) {
    // Never compact or resubmit on failure. An incomplete folder is recovery data,
    // not an executable handoff, and the earlier successful pointer is untouched.
    // A changed session must not show the old job's result in the new view.
    if (job === ctl.active && job.revision === ctl.revision) change($, ctl, {
      phase: body ? 'unsaved' : 'failed', stage: body ? '내용 생성됨 · 완료 저장 미확인' : '인계 미완성',
      record: body && record ? { ...record, verified: false } : null,
      note: reason(error) + (ctl.current.sourceDirectory ? ' 확보한 자료는 표시된 폴더에 남아 있습니다.' : ''),
    })
  } finally {
    if (ctl.active === job) ctl.active = null
    if (ctl.current.phase === 'working') change($, ctl, { phase: 'failed', stage: '인계 미완성', note: '생성이 중단되거나 작업 상태가 바뀌었습니다. 기존 대화는 유지됩니다.' })
  }
  return ctl.current
}

export async function copy($, ctl, kind = 'start', surface) {
  if (ctl.active) { change($, ctl, { note: '인계 생성이 끝난 뒤 복사하세요.' }); return false }
  const version = ctl.revision
  await load($, ctl)
  if (ctl.active || version !== ctl.revision) return false
  const r = ctl.current.record
  if (!r || (kind === 'start' && !r.verified)) { change($, ctl, { note: '저장이 확인된 인계문이 없습니다. 본문이 있으면 미리보기에서 확인할 수 있습니다.' }); return false }
  const text = kind === 'body' ? ((r.verified ? '' : '> 저장 미확인 결과입니다. 최신 상태와 원문을 다시 확인하세요.\n\n') + r.body) : startText(r)
  try {
    const result = await $.ui.copy({ text, ...(surface ? { surface } : {}) })
    if (!result?.isCopied) throw new Error(copyFailure(result?.reason))
    if (version !== ctl.revision || ctl.current.record !== r) return true
    change($, ctl, { note: '복사했습니다. 새 대화에 직접 붙여넣고 검토한 뒤 전송하세요.' }); return true
  } catch (error) {
    if (version !== ctl.revision || ctl.current.record !== r) return false
    change($, ctl, { note: '자동 복사 실패: ' + reason(error) + ' 미리보기의 시작 문구 또는 저장 파일에서 직접 복사하세요.' }); return false
  }
}

// UiCopyResult reasons, in words a person can act on.
function copyFailure(code) {
  if (code === 'no-surface') return '복사할 화면이 연결되어 있지 않습니다.'
  if (code === 'no-clipboard') return '이 화면은 클립보드 복사를 지원하지 않습니다.'
  if (code === 'refused') return '클립보드 쓰기가 거부되었습니다.'
  return code || '이 화면에서 복사 API를 지원하지 않습니다.'
}
