// Deliberately reintroduce known failure modes in disposable copies.
// This detects the named defects; it is not an exhaustive mutation score.
import { cp, mkdtemp, readFile, writeFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawnSync } from 'node:child_process'
import assert from 'node:assert/strict'

const root = dirname(dirname(fileURLToPath(import.meta.url)))
const changes = [
  { name: '미리보기 창 matcher에서 requestId를 빼서 다른 창을 가로챔', file: 'register.js', pattern: '^a foreign pane is not intercepted',
    from: "{ component: 'Pane', requestId: PANE }", to: "{ component: 'Pane' }" },
  { name: '재로드 시 자기 /handoff를 충돌로 오인', file: 'register.js', pattern: '^a reload re-registers',
    from: "&& !(command.source === 'plugin' && (command.plugin === NAME || (ownedBefore && !command.plugin))))", to: '&& true)' },
  { name: '재로드 뒤 이름 없이 남은 자기 /handoff를 남의 것으로 오인 (0.1.2 결함)', file: 'register.js', pattern: '^a reload in the same session takes back',
    from: '(command.plugin === NAME || (ownedBefore && !command.plugin))', to: 'command.plugin === NAME' },
  { name: '세션 기록 없이 이름 없는 /handoff를 가로챔', file: 'register.js', pattern: '^every other owner of /handoff is yielded to',
    from: '(ownedBefore && !command.plugin)', to: '!command.plugin' },
  { name: '상태 변경 시 화면 갱신 요청을 제거', file: 'controller.js', pattern: '^generation progress asks for redraws',
    from: "try { $.ui.invalidate('ui.render') } catch { /* display only */ }", to: '// mutation: no redraw' },
  { name: '사용자 지시를 다시 1,000자로 절단', file: 'content.js', pattern: '^long Korean text,',
    from: 'text: m.text, toolResultCount: count', to: 'text: m.text.slice(0, 1000), toolResultCount: count' },
  { name: 'Windows USERPROFILE 우선순위 제거', file: 'storage.js', pattern: '^path resolution: USERPROFILE before HOME$',
    from: "(await $.env.get('USERPROFILE')) || (await $.env.get('HOME'))", to: "(await $.env.get('HOME'))" },
  { name: '저장 내용 불일치를 성공으로 오인', file: 'storage.js', pattern: '^source read-back mismatch',
    from: "if (back !== text) throw new Error('저장 후 내용이 일치하지 않습니다: ' + path)", to: '// mutation: read-back mismatch is ignored' },
  { name: '생성 중 변경된 대화를 그대로 완료 처리', file: 'controller.js', pattern: '^new conversation content during generation',
    from: "if (await digest(JSON.stringify(now)) !== job.snapshotHash) throw new Error('자료 확보 이후 대화가 변경되었습니다. 원문은 남기고 완료 처리를 중단했습니다.')", to: '// mutation: changed transcript is ignored' },
]
let caught = 0
for (const change of changes) {
  const temporary = await mkdtemp(join(tmpdir(), 'manual-handoff-mutation-'))
  try {
    await cp(join(root, 'hooks'), join(temporary, 'hooks'), { recursive: true })
    await cp(join(root, 'tests'), join(temporary, 'tests'), { recursive: true })
    await cp(join(root, 'package.json'), join(temporary, 'package.json'))
    const path = join(temporary, 'hooks', change.file)
    const original = await readFile(path, 'utf8')
    assert.equal(original.split(change.from).length, 2, 'Mutation must target exactly one statement')
    await writeFile(path, original.replace(change.from, change.to))
    const syntax = spawnSync(process.execPath, ['--check', path], { encoding: 'utf8' })
    assert.equal(syntax.status, 0, syntax.stderr)
    const run = spawnSync(process.execPath, ['--test', '--test-reporter=tap', '--test-name-pattern=' + change.pattern, 'tests/all.test.mjs'], { cwd: temporary, encoding: 'utf8', timeout: 20000, maxBuffer: 64 * 1024 * 1024 })
    assert.ok(!run.error, String(run.error))
    assert.equal(run.status, 1, 'Expected an assertion failure for ' + change.name)
    assert.match(run.stdout, /failureType: 'testCodeFailure'/)
    assert.match(run.stdout, /# cancelled 0/)
    const failed = [...run.stdout.matchAll(/^not ok .*$/gm)].map(x => x[0])
    assert.ok(failed.length)
    caught++
    console.log(`DETECTED: ${change.name}\n  ${failed.join('\n  ')}`)
  } finally { await rm(temporary, { recursive: true, force: true }) }
}
console.log(`RESULT: ${caught}/${changes.length} targeted mutations detected; release files unchanged.`)
