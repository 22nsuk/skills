import { FORMAT, FILE_BYTES, bytes, digest } from './content.js'

const slash = text => text.replace(/\\/g, '/')
export const safeSession = id => id.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 96) || 'session'

export function localAbsolute(value, windows) {
  if (typeof value !== 'string' || !value || /[\x00-\x1f]/.test(value)) throw new Error('로컬 절대경로가 필요합니다.')
  const path = slash(value)
  if (path.startsWith('//')) throw new Error('네트워크·UNC·장치 경로는 호스트 파일 API가 제한합니다. 로컬 폴더를 지정하세요.')
  const drive = /^[a-z]:\//i.test(path)
  if ((!drive && !path.startsWith('/')) || (windows && !drive)) throw new Error('현재 드라이브에 의존하지 않는 로컬 절대경로를 지정하세요.')
  if (path.split('/').includes('..')) throw new Error('보관 경로에서 .. 대신 정규화한 절대경로를 사용하세요.')
  if (drive && /[:*?"<>|]/.test(path.slice(2))) throw new Error('Windows 파일명에 사용할 수 없는 문자가 있습니다.')
  return path.length > 1 ? path.replace(/\/+$/, '') : path
}

export async function archiveRoot($, configured, cwd) {
  const windows = /^[a-z]:[\\/]/i.test(cwd) || (await $.env.get('OS')) === 'Windows_NT'
  let value = configured
  if (!value) {
    const config = await $.env.get('CLAUDE_CONFIG_DIR')
    value = config ? config.replace(/[\\/]+$/, '') + '/handoffs/manual-handoff' : '~/.claude/handoffs/manual-handoff'
  }
  if (/^~(?:[\\/]|$)/.test(value)) {
    const home = (await $.env.get('USERPROFILE')) || (await $.env.get('HOME'))
    if (!home) throw new Error('USERPROFILE/HOME을 찾지 못했습니다. archiveDir에 로컬 절대경로를 지정하세요.')
    value = localAbsolute(home, windows) + slash(value.slice(1))
  }
  return localAbsolute(value, windows)
}

export async function writeNew($, path, text) {
  if (bytes(text) > FILE_BYTES) throw new Error('파일 API 한도를 넘습니다. 잘라 저장하지 않습니다.')
  if (await $.fs.exists(path)) throw new Error('기존 파일은 덮어쓰지 않습니다: ' + path)
  await $.fs.write(path, text) // documented to create parent directories
  const back = await $.fs.read(path)
  if (back !== text) throw new Error('저장 후 내용이 일치하지 않습니다: ' + path)
  return { name: path.split('/').at(-1), bytes: bytes(text), sha256: await digest(text) }
}

export async function newDirectory($, root, sessionId, now) {
  // UUID when the host exposes it; otherwise a non-secret random filename suffix.
  const random = typeof crypto.randomUUID === 'function' ? crypto.randomUUID() :
    Array.from({ length: 4 }, () => Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, '0')).join('')
  const stamp = now.replace(/[:.]/g, '-')
  const directory = `${root}/${safeSession(sessionId)}/${stamp}-${random}`
  if (await $.fs.exists(directory)) throw new Error('인계 폴더 이름이 충돌했습니다. 다시 실행하세요.')
  return directory
}

export async function remember($, record) {
  // This is only a pointer, not another copy of the transcript or source archive.
  await $.store.set(`last:${record.sessionId}`, { cwd: record.cwd, manifestPath: record.manifestPath })
}

export async function restore($, root, sessionId, cwd) {
  const pointer = await $.store.get(`last:${sessionId}`)
  if (!pointer || pointer.cwd !== cwd || typeof pointer.manifestPath !== 'string') return null
  const prefix = `${root}/${safeSession(sessionId)}/`
  const path = pointer.manifestPath
  if (!path.startsWith(prefix) || !/^[^/]+\/manifest\.json$/.test(path.slice(prefix.length)) || path.includes('/../')) throw new Error('저장된 인계 포인터의 범위가 맞지 않습니다.')
  const manifest = JSON.parse(await $.fs.read(path))
  if (manifest.format !== FORMAT || manifest.sessionId !== sessionId || manifest.cwd !== cwd || manifest.handoff?.name !== 'handoff.md') throw new Error('저장된 인계 정보가 현재 세션과 일치하지 않습니다.')
  const directory = path.slice(0, -'/manifest.json'.length)
  const handoffPath = directory + '/handoff.md'
  const body = await $.fs.read(handoffPath)
  if (typeof body !== 'string' || await digest(body) !== manifest.handoff.sha256) throw new Error('인계 파일이 저장 이후 변경되었거나 손상되었습니다.')
  // Read and verify sources too. A body alone is not a verified complete bundle.
  if (!Array.isArray(manifest.sources) || !manifest.sources.length) throw new Error('원문 보관 목록이 없습니다.')
  for (const file of manifest.sources) {
    if (!/^source-messages(?:-\d{3,})?\.jsonl$/.test(file.name)) throw new Error('잘못된 원문 파일명입니다.')
    const content = await $.fs.read(directory + '/' + file.name)
    if (await digest(content) !== file.sha256) throw new Error('원문 보관 파일이 변경되었거나 손상되었습니다: ' + file.name)
  }
  return { ...manifest, directory, handoffPath, manifestPath: path, body, verified: true, restored: true }
}
