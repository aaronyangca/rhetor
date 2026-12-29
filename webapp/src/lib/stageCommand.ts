import type { Stage } from './types'

/**
 * Typed stage commands — deterministic, never the model's judgement.
 *
 * Recognised (any capitalisation, optional "ok", "let's", "please", trailing
 * punctuation):
 *   "move to stage 3", "advance to 3", "go to 3", "onto stage three",
 *   "move on to the next stage", "next stage", "move on", "next", "continue"
 * A bare number only counts right after "<verb> (on) to/onto", so "move seed 3
 * to the top" or "advance the 3rd argument" stay ordinary chat. Bare "move on" /
 * "next" only count as the whole message, so "let's move on to G2's evidence"
 * stays chat too. Anything with a hold-back word ("don't", "not yet") is chat.
 */

export type StageCommand =
  | { kind: 'help' }
  | { kind: 'advance'; to: Stage }
  | { kind: 'back'; to: Stage }
  | { kind: 'skip'; to: Stage }
  | null

const HOLD_BACK = /\b(don'?t|do not|dont|shouldn'?t|not yet|wait|hold on|hold off|stay|remain|keep|before)\b/
const VERB = '(?:move|advance|go|proceed|continue|jump|skip|head|progress|switch)'
const NUM: Record<string, number> = { '1': 1, one: 1, '2': 2, two: 2, '3': 3, three: 3 }
const N = '(1|2|3|one|two|three)'

const POLITE = /^(?:(?:ok(?:ay)?|alright|great|cool|nice|sure|yes|yep|good)[,.!]*\s+)?(?:(?:let'?s|lets|please|can we|can you|i want to|we can|now)\s+)*/

export function parseStageCommand(text: string, current: Stage): StageCommand {
  const t = text.trim().toLowerCase().replace(/[’']/g, "'")
  if (t === '?' || t === 'help' || t === '/help') return { kind: 'help' }
  if (HOLD_BACK.test(t)) return null

  let to: number | null = null
  const stageN = t.match(new RegExp(`\\b(?:stage|phase)\\s*${N}\\b`))
  const verbToN = t.match(new RegExp(`\\b${VERB}(?:\\s+(?:on|back))?\\s+(?:to|onto|into|on to)\\s+(?:the\\s+)?${N}\\b(?!\\s*(?:st|nd|rd|th)\\b)`))
  const hasVerb = new RegExp(`\\b${VERB}\\b`).test(t) || /\b(onto|on to|ready for|start)\b/.test(t)

  if (stageN && hasVerb) to = NUM[stageN[1]]
  else if (verbToN) to = NUM[verbToN[1]]
  else if (/\bnext (?:stage|phase|step)\b/.test(t) && (hasVerb || /^\W*next (?:stage|phase|step)\W*$/.test(t.replace(POLITE, ''))))
    to = current + 1
  else {
    const bare = t.replace(POLITE, '').replace(/[.!\s]+$/, '')
    if (/^(?:move on|moving on|next|continue|proceed|go on|onwards?|advance|carry on)$/.test(bare)) to = current + 1
  }

  if (to === null || to === current) return null
  if (to === current + 1 && to <= 3) return { kind: 'advance', to: to as Stage }
  if (to < current) return { kind: 'back', to: to as Stage }
  if (to <= 3) return { kind: 'skip', to: to as Stage }
  return null
}
