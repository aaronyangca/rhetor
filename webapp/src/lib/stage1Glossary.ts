/**
 * Plain-language rundowns of Stage 1's sections and passes, shown behind the
 * ⓘ next to each heading. Written for someone who has never seen the method;
 * drawn from what idea.md tells the model each part is for.
 */

export interface Explainer {
  summary: string
  /** Extra lines shown under the summary, e.g. how to read a seed. */
  details?: string[]
}

const SEED_KEY = [
  'How to read a seed line:',
  'The number is the idea’s ID — later stages refer to it by number.',
  'The italic text before the colon is what produced the idea: a principle, an affected group, or the two ideas that were crossed.',
  'The sentence is the idea itself, kept to one line on purpose. It gets developed into a full argument in Stage 2.',
  'The tag at the end says what kind of argument it is: Principled (about what is right), Pragmatic (about what actually happens), or both. “low-confidence” means it may not hold up.',
  '(STANDARD) marks an obvious idea most teams will also think of — valid, but not where your edge is.',
]

type Side = 'gov' | 'opp'

export function explainerFor(title: string, yourSide: Side | null): Explainer | null {
  const t = title.toLowerCase()

  if (t.includes('scope'))
    return {
      summary:
        'The motion’s key word covers several different real-life situations. This lists them and says which ones your case covers (In) and which it sets aside (Out), with the reason — so no argument later quietly pretends the other cases don’t exist.',
    }
  if (t.includes('classification'))
    return {
      summary:
        'What kind of motion this is, and what that means for the round. The motion type (e.g. “THW” = a policy, “THBT” = a belief) sets what each side has to prove. Fiat is what you are allowed to assume happens if the motion passes. The topic domains are the areas of life the debate touches.',
    }
  if (t.includes('government') || t.includes('opposition')) {
    const side: Side = t.includes('government') ? 'gov' : 'opp'
    const who =
      side === 'gov'
        ? 'Government — the side arguing for the motion'
        : 'Opposition — the side arguing against the motion'
    const yours =
      yourSide === null ? '' : yourSide === side ? ' This is your side.' : ' This is the other side: what you should expect to face.'
    return {
      summary: `Rough argument ideas (“seeds”) for ${who}.${yours} They are grouped by the pass that produced them and are deliberately unscored — scoring happens in Stage 2.`,
      details: SEED_KEY,
    }
  }
  if (t.includes('values'))
    return {
      summary:
        'Ideas that start from principles — rights, fairness, freedom, harm, dignity — and ask what each one says about this motion.',
    }
  if (t.includes('domain'))
    return {
      summary:
        'Ideas that start from who and what is affected — the economy, health, the law, families, specific groups of people — and ask what actually happens to them.',
    }
  if (t.includes('combination'))
    return {
      summary:
        'Ideas made by crossing a principle with an affected area from the two sweeps above, e.g. “Dignity (3) × Health (12)” crosses seeds 3 and 12. This is where the less obvious, harder-to-answer arguments come from. A line marked “Attempted” is a cross that was tried and produced nothing workable.',
    }
  if (t.includes('coverage'))
    return {
      summary:
        'A check on the idea pool before moving on: areas that produced no ideas, principles that went unused, whether one side’s list is thinner than the other’s, which ideas are the obvious “standard” ones, and overlaps to sort out in Stage 2.',
    }
  return null
}
