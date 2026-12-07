import { createController, load, generate, copy } from './controller.js'
import { parseArgs, startText, textSegments } from './content.js'

const NAME = 'manual-handoff'
const COMMAND = 'handoff'
const PANE = 'manual-handoff-preview'
const HELP = [
  '/handoff — 원문을 먼저 저장하고 인계문을 새로 작성합니다.',
  '/handoff <강조할 내용> — 다른 제약을 지우지 않고 초점을 지정합니다.',
  '/handoff show — 마지막 결과를 미리 봅니다. 모델을 호출하지 않습니다.',
  '/handoff copy — 저장된 인계 파일을 읽는 시작 문구를 복사합니다.',
  '/handoff copy body — 인계문 본문을 복사합니다. 원문 근거 파일은 포함하지 않습니다.',
  '/handoff -- show — 예약된 단어를 생성 초점으로 전달할 때 사용합니다.',
  '기존 대화의 압축·초기화·모델 변경·자동 전송은 하지 않습니다.',
  '복사를 지원하지 않는 화면에서는 미리보기 또는 저장 파일에서 직접 복사하세요.',
].join('\n')

// Engine rule: `$` is spelled `$.noun.method(...)` at each call site and is
// passed only to functions declared at the top level of a module file. It is
// never kept in a variable for later. Every helper that needs `$` lives here,
// at the top level, and takes the per-session `view` explicitly.

function info($, text) {
  try { $.ui.log(text) } catch { /* optional UI */ }
}

function refresh($) {
  try { $.ui.invalidate('ui.render') } catch { /* display is not storage */ }
}

// Who already serves /handoff, in words that tell the person what to switch off.
function owner(command) {
  if (command.source === 'plugin') return `플러그인 ${command.plugin || '(이름 미상)'}`
  if (command.source === 'user') return '사용자·프로젝트 명령 파일'
  if (command.source === 'mcp') return 'MCP 프롬프트'
  return 'Claude Code 기본 명령'
}

// Which existing /handoff this mod must leave alone. `commands` is what
// `$.command.list()` returned: { name, description, source, plugin? } each.
// `ownedBefore` is this session's record (`$.state`) that this mod registered
// /handoff before the current load. Returns the CommandInfo that blocks
// registration, or undefined.
//
// Only this mod's own earlier registration (left over across a reload) is not
// a conflict: registering the same name again replaces it. The engine lists
// that leftover as a plugin command WITHOUT naming its plugin (seen on Claude
// Code 2.1.332: a hot reload, /reload-plugins, or the desktop app reloading
// every session after a plugin install), so a nameless plugin /handoff counts
// as our own only when this session's record says we registered one.
// Everything else is yielded to: another named plugin, the person's own
// command file (`user`), an MCP prompt, a built-in (whose name the engine
// refuses anyway), and a nameless plugin command in a session where this mod
// never registered /handoff, so the mod never takes over an owner it cannot
// identify.
export function findConflict(commands, ownedBefore = false) {
  return commands.find(command => command.name === COMMAND
    && !(command.source === 'plugin' && (command.plugin === NAME || (ownedBefore && !command.plugin))))
}

// This session's record of owning /handoff. `$.state` outlives a reload of the
// module (its own variables start over), which is exactly the gap: the engine
// keeps our earlier registration but forgets whose it is. Declared in
// types/index.d.ts. Either call failing only costs reload recognition.
const OWNS = { plugin: 'manual-handoff', key: 'ownsCommand' }

async function ownedEarlier($) {
  try { return (await $.state.get(OWNS)).value === true } catch { return false }
}

async function rememberOwnership($, owned) {
  try { await $.state.set(OWNS, owned) } catch { /* only reload recognition depends on it */ }
}

async function preview($, view) {
  await load($, view.ctl)
  view.visible = true
  try {
    const result = await $.ui.open({ id: PANE, title: '새 대화용 인계 자료', closeOnEscape: true })
    if (!result.isPlaced) info($, `미리보기 화면을 열지 못했습니다 (${result.reason}). 저장 폴더: ${view.ctl.get().sourceDirectory || '없음'}`)
  } catch (error) {
    info($, '미리보기를 지원하지 않습니다. ' + (view.ctl.get().record?.handoffPath || String(error)))
  }
  refresh($)
}

function draw($, e, rest, view, expanded) {
  const state = view.ctl.get()
  const { Box, Text, Button } = $.ui.resolve(e)
  const text = value => h(Text, {}, value)
  // Presses are answered by the `ui.press` hook below, by key; the closure is inert.
  const button = (key, label) => h(Button, { key, label, onPress: () => undefined })
  const rows = [rest, text(state.stage || 'Manual Handoff')]
  if (state.note) rows.push(text(state.note))
  if (state.sourceDirectory) rows.push(text('보관 폴더: ' + state.sourceDirectory))
  if (state.phase === 'working') rows.push(button('handoff-cancel', '결과 폐기 요청'))
  if (state.record) {
    const r = state.record
    rows.push(text(r.verified ? '저장 일치 확인됨 · 요약 정확성은 별도 검토 필요' : '저장 확인 안 됨 · 본문만 확인 가능'))
    if (r.restored) rows.push(text('과거 기준의 인계문입니다. 이후 변경 사항을 다시 확인하세요.'))
    const actions = []
    if (r.verified) actions.push(button('handoff-copy-start', '시작 문구 복사'))
    actions.push(button('handoff-copy-body', '본문 복사'))
    if (!expanded) actions.push(button('handoff-preview', '미리보기'))
    rows.push(h(Box, { flexDirection: 'row', gap: 1 }, ...actions))
    if (expanded) {
      if (r.verified) rows.push(text('새 대화용 시작 문구'), text(startText(r)))
      const pages = textSegments(r.body, 10000)
      const index = Math.min(view.page, pages.length - 1)
      rows.push(text(`인계문 미리보기 ${index + 1}/${pages.length} · 전체 본문은 저장 파일에 있습니다.`), text(pages[index]))
      const navigation = []
      if (index > 0) navigation.push(button('handoff-previous', '이전'))
      if (index < pages.length - 1) navigation.push(button('handoff-next', '다음'))
      if (navigation.length) rows.push(h(Box, { flexDirection: 'row', gap: 1 }, ...navigation))
    }
  } else if (expanded && state.phase === 'idle') rows.push(text(HELP))
  rows.push(button('handoff-dismiss', '닫기'))
  // Plain text, not HTML or auto-linked Markdown: no remote content is loaded.
  return h(Box, { flexDirection: 'column', gap: 1 }, ...rows.filter(value => value !== undefined && value !== null))
}

export function register(on, options) {
  // Module state: a hot reload starts it over; `load` restores the last saved
  // result from the plugin store, so nothing here needs to survive a reload.
  const view = { ctl: createController(options), owned: false, page: 0, visible: false }

  on('session.start', async ($, e, next) => {
    view.owned = false
    // Do not replace another owner's /handoff. No alternative hidden command name.
    try {
      const conflict = findConflict(await $.command.list(), await ownedEarlier($))
      if (conflict) {
        info($, `Manual Handoff: ${owner(conflict)}의 /handoff가 이미 있어 등록하지 않았습니다. 그쪽을 끄고 /reload-plugins를 실행하세요.`)
      } else {
        await $.command.register({ name: COMMAND, description: '현재 대화는 남기고 새 대화용 인계문을 저장·미리보기', argumentHint: '[초점 | show | copy | copy body | help]' })
        view.owned = true
      }
    } catch (error) { info($, 'Manual Handoff 명령을 등록하지 못했습니다: ' + String(error)) }
    // Record the outcome either way: after yielding, a later nameless /handoff
    // is not ours to take over.
    await rememberOwnership($, view.owned)
    return next(e)
  })

  on('command.run', { command: COMMAND }, async ($, e, next) => {
    if (!view.owned) return next(e)
    if (e.origin?.kind === 'plugin') { info($, '자동 호출하지 않습니다. 사용자가 직접 /handoff를 실행하세요.'); return {} }
    const command = parseArgs(e.args)
    if (command.action === 'help') { info($, HELP); return {} }
    if (command.action === 'show') { view.page = 0; await preview($, view); return {} }
    if (command.action.startsWith('copy')) {
      await copy($, view.ctl, command.action === 'copy body' ? 'body' : 'start')
      await preview($, view); return {}
    }
    view.visible = true; view.page = 0
    await generate($, view.ctl, command.focus, next.signal)
    const state = view.ctl.get()
    if (state.phase !== 'idle') info($, `${state.stage}\n${state.note}\n${state.sourceDirectory ? '보관 폴더: ' + state.sourceDirectory : ''}`)
    // No response text is injected as a model-facing command result.
    // The band, pane and ui.log are display-only.
    if (state.record || state.phase === 'failed') await preview($, view)
    return {}
  }).catch(($, e, next) => {
    // A failed hook would otherwise be skipped and the run reported as unanswered.
    if (next.called) return next(e)
    info($, 'Manual Handoff 실행 중 예기치 않은 오류가 발생했습니다. 기존 대화는 변경하지 않았습니다.')
    return {}
  })

  // Observe main-loop lifetime only; do not rewrite turns or compactions.
  on('turn.start', async ($, e, next) => {
    if (!e.agentId && next.origin?.plugin !== NAME) {
      view.ctl.turnStarted()
      if (view.visible) refresh($)
    }
    return next(e)
  })
  on('turn.complete', async ($, e, next) => {
    if (!e.agentId && next.origin?.plugin !== NAME) view.ctl.turnFinished()
    return next(e)
  })
  on('session.end', async ($, e, next) => {
    view.ctl.endSession(); view.visible = false; view.page = 0
    refresh($)
    return next(e)
  })

  on('ui.press', { plugin: NAME }, async ($, e, next) => {
    switch (e.element) {
      case 'handoff-preview': view.page = 0; await preview($, view); break
      case 'handoff-copy-start': await copy($, view.ctl, 'start', e.surface); break
      case 'handoff-copy-body': await copy($, view.ctl, 'body', e.surface); break
      case 'handoff-cancel': view.ctl.cancel(); break
      case 'handoff-dismiss': view.visible = false; await $.ui.close({ id: PANE }); break
      case 'handoff-next': view.page++; break
      case 'handoff-previous': view.page = Math.max(0, view.page - 1); break
      default: return next(e)
    }
    refresh($)
    return { element: e.element }
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (!view.owned || !view.visible || e.props?.hasSurvey) return next(e)
    return draw($, e, await next(e), view, false)
  })
  // Pane identity is the RenderInput's requestId; the matcher keeps other panes away.
  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e, next) => {
    if (!view.owned) return next(e)
    return draw($, e, await next(e), view, true)
  })
}
