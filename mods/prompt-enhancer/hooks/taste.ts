// Pure helpers for learning from how a rewrite was sent (register.tsx keeps the records).

// Characters without spaces, case or NFC/NFD spelling.
const plain = (s: string) => Array.from(s.normalize('NFC').toLowerCase().replace(/\s+/g, ''))

// Runs of three neighbouring characters.
function runs(chars: string[]) {
  const out = new Set<string>()
  for (let i = 0; i + 2 < chars.length; i++) out.add(chars.slice(i, i + 3).join(''))
  return out
}

// Whether `sent` is an edit of `rewrite` rather than some other prompt: most of the shorter
// one is in the longer one. Cutting a rewrite down or adding to it keeps this high, while
// other prompts share only request endings ("확인해 주세요"). A short text can be nothing
// but such an ending, so it is not judged: a missed lesson is cheaper than a wrong one.
const RELATED = 0.7
const MIN_CHARS = 20
export function isRelated(sent: string, rewrite: string) {
  const [a, b] = [plain(sent), plain(rewrite)]
  // A short rewrite counts only when it was sent whole, with more around it.
  if (b.length > 0 && b.length < MIN_CHARS) return a.join('').includes(b.join(''))
  if (a.length < MIN_CHARS) return false
  const [small, large] = a.length <= b.length ? [runs(a), runs(b)] : [runs(b), runs(a)]
  if (!small.size) return false
  let shared = 0
  for (const run of small) if (large.has(run)) shared++
  return shared / small.size >= RELATED
}

// The middle value, so one very long or very short edit does not decide the advice.
export function median(ns: number[]) {
  if (!ns.length) return 0
  const s = [...ns].sort((a, b) => a - b)
  const mid = s.length >> 1
  return s.length % 2 ? s[mid]! : (s[mid - 1]! + s[mid]!) / 2
}
