// Runs against the Claude Code engine itself: `claude plugin test <plugin root>`.
// Unlike tests/*.mjs (a hand-written mock host), this loads hooks/register.js the
// way a session does, so a module the engine refuses fails here, and every
// drawing is validated by each surface's element table.
import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const PLUGIN = 'manual-handoff'
const PANE = 'manual-handoff-preview'
const CWD = 'C:/work/project'
const ANSWER = [1, 2, 3, 4, 5, 6, 7].map(n => `## ${n}. 항목\n${n}번의 확인된 상태.`).join('\n\n') + '\n<!-- manual-handoff:end -->'
const COMPOSER = { kind: 'composer' } as const
const PRESENTATION = { isFullscreen: false, columns: 120 }
const PANE_PROPS = {
  title: '새 대화용 인계 자료', isFocused: true, bodyColumns: 80, placement: 'dock',
  scroll: { offset: 0, bodyRows: 40 }, view: {},
} as const

type World = {
  files: Map<string, string>
  logs: string[]
  forks: unknown[]
  registered: string[]
  copies: string[]
  redraws: string[]
}

// Everything beneath the plugin: each hook answers a `$` call as the engine would.
function world(on: On, commands: unknown[] = []): World {
  const w: World = { files: new Map(), logs: [], forks: [], registered: [], copies: [], redraws: [] }
  mock.store(on)
  mock.env(on, { USERPROFILE: 'C:\\Users\\person', OS: 'Windows_NT' })
  on('session.start', (_: unknown, e: { cwd: string }) => ({ cwd: e.cwd }))
  on('session.id', () => ({ value: 'session-one' }))
  on('session.cwd', () => ({ value: CWD }))
  on('session.model', () => ({ value: 'claude-opus-5-5' }))
  on('session.messages', () => ({ value: [
    { role: 'user', text: '현재 제약을 보존하세요.', toolUses: [] },
    { role: 'assistant', text: '구현은 완료했습니다.', toolUses: [] },
  ] }))
  on('agent.list', () => ({ value: [] }))
  on('fs.exists', (_: unknown, e: { path: string }) => ({ value: w.files.has(e.path) }))
  on('fs.write', (_: unknown, e: { path: string; text: string }) => { w.files.set(e.path, e.text); return { value: undefined } })
  on('fs.read', (_: unknown, e: { path: string }) => ({ value: w.files.get(e.path) ?? '' }))
  on('model.fork', (_: unknown, e: unknown) => {
    w.forks.push(e)
    return { value: { isAnswered: true, text: ANSWER, usage: { input_tokens: 10, output_tokens: 20, cache_read_input_tokens: 0, cache_creation_input_tokens: 0 } } }
  })
  on('command.list', () => ({ value: commands }))
  on('command.register', (_: unknown, e: { name: string }) => { w.registered.push(e.name); return { value: { command: e.name } } })
  on('ui.log', (_: unknown, e: { text: string }) => { w.logs.push(e.text); return { value: undefined } })
  on('ui.invalidate', (_: unknown, e: { event: string }) => { w.redraws.push(e.event); return { value: undefined } })
  on('ui.open', () => ({ value: { isPlaced: true } }))
  on('ui.close', () => ({ value: undefined }))
  on('ui.copy', (_: unknown, e: { text: string }) => { w.copies.push(e.text); return { value: { isCopied: true } } })
  return w
}

const run = (args: string) => ({ command: 'handoff', args, origin: COMPOSER, presentation: PRESENTATION })

test('the engine loads the module and session start registers /handoff', async ($, on) => {
  const w = world(on)
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  expect(w.registered).toEqual(['handoff'])
})

test('another owner of /handoff is left alone and named', async ($, on) => {
  const w = world(on, [{ name: 'handoff', description: 'x', source: 'plugin', plugin: 'handoff-compact' }])
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  expect(w.registered).toEqual([])
  expect(w.logs.join('\n')).toMatch(/handoff-compact/)
})

test('a reload re-registers over its own earlier /handoff', async ($, on) => {
  const w = world(on, [{ name: 'handoff', description: 'x', source: 'plugin', plugin: PLUGIN }])
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  expect(w.registered).toEqual(['handoff'])
  await $.command.run(run('help'))
  expect(w.logs.join('\n')).toMatch(/\/handoff show/)
})

// What a real reload looks like on 2.1.332: the earlier registration is listed
// without `plugin`, and only the session's `$.state` says it was this mod's.
test('after a reload, its own nameless /handoff is taken back', async ($, on) => {
  const w = world(on, [{ name: 'handoff', description: 'x', source: 'plugin' }])
  on('state.get', () => ({ value: { value: true, version: 1 } }))
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  expect(w.registered).toEqual(['handoff'])
  await $.command.run(run('help'))
  expect(w.logs.join('\n')).toMatch(/\/handoff show/)
})

test('a nameless /handoff in a session it never registered in is left alone', async ($, on) => {
  const w = world(on, [{ name: 'handoff', description: 'x', source: 'plugin' }])
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  expect(w.registered).toEqual([])
  expect(w.logs.join('\n')).toMatch(/이름 미상/)
})

test('help costs no model call and writes nothing', async ($, on) => {
  const w = world(on)
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  await $.command.run(run('help'))
  expect(w.forks.length).toBe(0)
  expect(w.files.size).toBe(0)
  expect(w.logs.join('\n')).toMatch(/\/handoff show/)
})

test('a plugin-originated run is refused without a model call', async ($, on) => {
  const w = world(on)
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  await $.command.run({ ...run(''), origin: { kind: 'plugin', name: 'other' } })
  expect(w.forks.length).toBe(0)
  expect(w.files.size).toBe(0)
})

test('/handoff saves sources, forks once, saves the bundle and draws it on every surface', async ($, on) => {
  const w = world(on)
  await $.session.start({ cwd: CWD, surface: 'desktop', isInteractive: true })
  await $.command.run(run('Windows 검증부터'))
  expect(w.forks.length).toBe(1)
  expect(w.files.size).toBe(3)
  // The engine hands fs calls native paths: on Windows `C:\...\handoff.md`.
  expect([...w.files.keys()].some(path => /[\\/]handoff\.md$/.test(path))).toBe(true)
  expect(w.redraws.length > 0 && w.redraws.every(event => event === 'ui.render')).toBe(true)

  for (const surface of ['terminal', 'desktop', 'vscode', 'mobile'] as const) {
    const ui = await $.ui.mount({ plugin: PLUGIN, component: 'Pane', requestId: PANE, props: PANE_PROPS, surface })
    expect((await ui.find({ type: 'Text', text: /새 대화용 시작 문구/ }))?.text).toBe('새 대화용 시작 문구')
    expect(await ui.find({ type: 'Text', text: /저장 일치 확인됨/ })).toBeDefined()
    await ui.unmount()
  }

  const ui = await $.ui.mount({ plugin: PLUGIN, component: 'Pane', requestId: PANE, props: PANE_PROPS, surface: 'desktop' })
  await ui.press({ key: 'handoff-copy-start' })
  expect(w.copies.length).toBe(1)
  expect(w.copies[0]).toMatch(/handoff\.md/)
  expect(w.forks.length).toBe(1)
  await ui.unmount()
})
