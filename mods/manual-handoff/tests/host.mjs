import { webcrypto } from 'node:crypto'
if (!globalThis.crypto) globalThis.crypto = webcrypto

export const USER = text => ({ role: 'user', text, toolUses: [] })
export const ASSISTANT = text => ({ role: 'assistant', text, toolUses: [] })
export const ANSWER = Array.from({ length: 7 }, (_, i) => `## ${i + 1}. 항목\n${i + 1}번의 확인된 상태와 제한.`).join('\n\n') + '\n<!-- manual-handoff:end -->'
export const REPLY = { isAnswered: true, text: ANSWER, usage: { input_tokens: 30, output_tokens: 120, cache_read_input_tokens: 1000, cache_creation_input_tokens: 0 } }
export const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => { resolve = yes; reject = no }); return { promise, resolve, reject } }

export function makeHost(overrides = {}) {
  let sessionId = overrides.sessionId || 'session-one', cwd = overrides.cwd || 'C:\\work\\프로젝트'
  let messages = overrides.messages || [USER('현재 제약을 보존하세요.'), ASSISTANT('구현은 완료했고 테스트는 아직 실행하지 않았습니다.')]
  let agents = overrides.agents || []
  const files = overrides.files || new Map(), store = overrides.store || new Map()
  // `$.state` is the session's and outlives a module reload: share one Map
  // between two hosts to stand for the same session before and after a reload.
  const state = overrides.state || new Map()
  const env = overrides.env || { USERPROFILE: 'C:\\Users\\사용자 이름', OS: 'Windows_NT' }
  const log = { calls: [], writes: [], forks: [], copies: [], notices: [], opens: [], registrations: [], reads: [], settings: [], invalidations: [] }
  const commands = [...(overrides.commands || [])]
  const hooks = []
  const $ = {
    env: { get: async name => env[name] },
    session: {
      id: async () => sessionId, cwd: async () => cwd,
      model: async () => 'claude-fable-5-2', messages: async () => structuredClone(messages),
    },
    agent: { list: async () => structuredClone(agents) },
    fs: {
      exists: async path => files.has(path),
      write: async (path, text) => { log.writes.push(path); files.set(path, text) },
      read: async path => { log.reads.push(path); if (!files.has(path)) throw new Error('ENOENT'); return files.get(path) },
    },
    store: { get: async key => store.get(key), set: async (key, value) => { store.set(key, structuredClone(value)) } },
    state: {
      get: async ref => { const held = state.get(`${ref.plugin}/${ref.key}`); return held ? structuredClone(held) : { value: undefined, version: 0 } },
      set: async (ref, value) => {
        const id = `${ref.plugin}/${ref.key}`, version = (state.get(id)?.version || 0) + 1
        state.set(id, { value: structuredClone(value), version }); return { isSet: true, version }
      },
    },
    model: { fork: async request => { log.forks.push(request); return structuredClone(REPLY) } },
    command: {
      list: async () => [...commands],
      register: async spec => { commands.push(spec); log.registrations.push(spec); return { command: spec.name } },
    },
    ui: {
      log: text => log.notices.push(text), toast: text => log.notices.push(text),
      invalidate: event => log.invalidations.push(event), open: async spec => { log.opens.push(spec); return { isPlaced: true } },
      close: async () => {}, copy: async args => { log.copies.push(args); return { isCopied: true } },
      resolve: () => ({ Box: 'Box', Text: 'Text', Button: 'Button' }),
    },
  }
  // Make accidental new capabilities fail instead of silently succeeding.
  const denied = new Proxy({}, { get: (_, key) => () => { throw new Error('FORBIDDEN capability: ' + String(key)) } })
  $.process = denied; $.http = denied; $.prompt = denied; $.config = denied; $.clock = denied
  const on = (event, a, b) => { hooks.push({ event, matcher: b ? a : {}, fn: b || a }); return { catch() {} } }
  async function fire(event, data = {}, signal) {
    const chain = hooks.filter(x => x.event === event && Object.entries(x.matcher).every(([key, value]) => data[key] === value))
    async function dispatch(i, e) {
      if (i === chain.length) return event === 'ui.render' ? null : {}
      const next = data => dispatch(i + 1, data)
      next.signal = signal || new AbortController().signal
      next.origin = { plugin: 'engine', tier: 'core' }
      return chain[i].fn($, e, next)
    }
    return dispatch(0, Object.freeze(data))
  }
  return { $, env, log, files, store, state, commands, hooks, on, fire,
    setMessages: value => { messages = value }, getMessages: () => messages,
    setSession: (id, dir = cwd) => { sessionId = id; cwd = dir },
    setAgents: value => { agents = value },
  }
}
