// Pure helpers for learning from how a rewrite was sent (register.tsx keeps the records).

// Pairs of neighbouring characters, ignoring spaces, case and NFC/NFD spelling.
function pairs(s: string) {
  const chars = Array.from(s.normalize('NFC').toLowerCase().replace(/\s+/g, ''))
  const out = new Set<string>()
  for (let i = 0; i + 1 < chars.length; i++) out.add(chars[i]! + chars[i + 1]!)
  return out
}

// Whether `sent` is an edit of `rewrite` rather than some other prompt: at least half of
// the shorter one's character pairs are in the longer one. Cutting a rewrite down or
// adding to it keeps this high; an unrelated prompt shares only common endings.
const RELATED = 0.5
export function isRelated(sent: string, rewrite: string) {
  const [a, b] = [pairs(sent), pairs(rewrite)]
  const [small, large] = a.size <= b.size ? [a, b] : [b, a]
  if (small.size < 3) return false // too short to tell
  let shared = 0
  for (const p of small) if (large.has(p)) shared++
  return shared / small.size >= RELATED
}

// The middle value, so one very long or very short edit does not decide the advice.
export function median(ns: number[]) {
  if (!ns.length) return 0
  const s = [...ns].sort((a, b) => a - b)
  const mid = s.length >> 1
  return s.length % 2 ? s[mid]! : (s[mid - 1]! + s[mid]!) / 2
}
