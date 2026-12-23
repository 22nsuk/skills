import { expect, test } from 'claude-code/testing'

import { isRelated, median } from './taste'

const REWRITE = '로그인 버그를 src/auth/에서 찾아 고쳐 주세요. 완료 기준: pnpm test 통과.'

test('an edit of the rewrite is related, however much it cuts or adds', () => {
  expect(isRelated('로그인 버그를 src/auth/에서 고쳐 주세요', REWRITE)).toBe(true)
  expect(isRelated(`${REWRITE} ${'그리고 문서도 바꿔 주세요. '.repeat(20)}`, REWRITE)).toBe(true)
  expect(isRelated(REWRITE.normalize('NFD'), REWRITE)).toBe(true)
})

test('another prompt is not, nor one too short to tell', () => {
  expect(isRelated('오늘 점심은 뭐 먹을지 추천해줘', REWRITE)).toBe(false)
  expect(isRelated('README에 설치 방법을 추가해 주세요', REWRITE)).toBe(false)
  expect(isRelated('통과', REWRITE)).toBe(false)
  // Only a common request ending is shared, or a whole stock phrase.
  const polite = '로그인 오류의 원인을 찾아 고치고, 고친 뒤에는 로그인이 되는지 확인해 주세요. 어떤 가정을 했는지 알려 주세요.'
  expect(isRelated('서울 날씨를 확인해 주세요', polite)).toBe(false)
  expect(isRelated('서울 날씨를 확인해 주세요. 그리고 우산이 필요한지 알려 주세요.', polite)).toBe(false)
  expect(isRelated('어떤 가정을 했는지 알려 주세요', polite)).toBe(false)
  expect(isRelated('', REWRITE)).toBe(false)
})

test('median ignores one extreme value', () => {
  expect(median([-40, -40, -40, 900])).toBe(-40)
  expect(median([1, 3])).toBe(2)
  expect(median([])).toBe(0)
})
