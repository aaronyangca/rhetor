import { ChevronRight, Info } from 'lucide-react'
import { useMemo, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { DocumentView } from './DocumentView'
import { explainerFor } from '../lib/stage1Glossary'

/**
 * Stage 1 has a fixed shape (idea.md § Document structure): Motion
 * Classification, an optional Definitional Scope Check, one section per side
 * with a sub-section per pass, then the Coverage Check. Because the shape is
 * known, the document is shown as collapsible sections instead of one long
 * scroll, and the scope check as an In / Out list you can filter.
 *
 * Only the view changes. The stored document — and the PDF and Markdown
 * exports made from it — stay the plain text the model wrote.
 */

interface Pass {
  title: string
  body: string
}

interface Section {
  title: string
  body: string
  passes: Pass[]
}

interface Parsed {
  preamble: string
  sections: Section[]
  /** "48 seeds generated…" — pulled out of whichever section it landed in. */
  countLine: string
  /** "**48 seeds cleared…**" */
  closingLine: string
}

const HEADING = /^(#{2,3})\s+(.+?)\s*#*\s*$/
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/
const COUNT = /^\s*\d+\s+seeds?\s+generated\b/i
const CLOSING = /^\s*\*{0,2}\s*\d+\s+seeds?\s+cleared\b/i
const SEED = /^\s{0,3}\d+[.)]\s/

function parse(markdown: string): Parsed {
  const out: Parsed = { preamble: '', sections: [], countLine: '', closingLine: '' }
  let section: Section | null = null
  let pass: Pass | null = null
  let fence = false
  const preamble: string[] = []

  const append = (line: string) => {
    if (pass) pass.body += line + '\n'
    else if (section) section.body += line + '\n'
    else preamble.push(line)
  }

  for (const line of markdown.split('\n')) {
    if (/^\s*(```|~~~)/.test(line)) fence = !fence
    const heading = !fence && HEADING.exec(line)
    if (heading) {
      const title = heading[2].replace(/\*\*/g, '').trim()
      if (heading[1].length === 2) {
        section = { title, body: '', passes: [] }
        out.sections.push(section)
        pass = null
      } else if (section) {
        pass = { title, body: '' }
        section.passes.push(pass)
      } else {
        // A pass heading before any section: give it a section of its own.
        section = { title, body: '', passes: [] }
        out.sections.push(section)
      }
      continue
    }
    if (!fence && RULE.test(line)) continue
    if (!fence && COUNT.test(line)) {
      out.countLine = line.trim()
      continue
    }
    if (!fence && CLOSING.test(line)) {
      out.closingLine = line.trim()
      continue
    }
    append(line)
  }
  out.preamble = preamble.join('\n').trim()
  return out
}

function seedCount(text: string): number {
  return text.split('\n').filter((l) => SEED.test(l)).length
}

const isScope = (title: string) => /definitional\s+scope/i.test(title)

// --- the scope check ---------------------------------------------------------

interface ScopeCase {
  name: string
  verdict: 'in' | 'out' | null
  reason: string
}

/**
 * One bullet per case: `- **Case** — In: why` (the idea.md shape). Older
 * documents wrote `— *in.* why` or put a parenthetical before the dash; both
 * are accepted. Anything else is shown as a case with no verdict.
 */
function parseScope(body: string) {
  const cases: ScopeCase[] = []
  const notes: string[] = []
  let current: ScopeCase | null = null

  for (const raw of body.split('\n')) {
    const item = /^\s{0,3}(?:[-*+]|\d+[.)])\s+(.*)$/.exec(raw)
    if (item) {
      const text = item[1]
      const m = /^(.*?)\s+[—–-]{1,2}\s+\*{0,2}(in|out)\b\*{0,2}\s*[.:,;—–-]?\*{0,2}\s*(.*)$/i.exec(text)
      current = m
        ? {
            name: m[1].trim(),
            verdict: m[2].toLowerCase() as 'in' | 'out',
            reason: m[3].trim().replace(/^\*+\s*/, ''),
          }
        : { name: text.trim(), verdict: null, reason: '' }
      cases.push(current)
    } else if (raw.trim() === '') {
      current = null
    } else if (current && /^\s+\S/.test(raw)) {
      current.reason += ' ' + raw.trim() // a wrapped continuation line
    } else {
      notes.push(raw)
    }
  }
  for (const c of cases) {
    // `— *out as an action* (…)` leaves one half of an emphasis pair behind.
    if ((c.reason.match(/\*/g) ?? []).length % 2) c.reason = c.reason.replace('*', '')
  }
  return { cases, notes: notes.join('\n').trim() }
}

const inline = (text: string) => (
  <ReactMarkdown
    remarkPlugins={[remarkGfm]}
    components={{ p: ({ children }) => <>{children}</> }}
  >
    {text}
  </ReactMarkdown>
)

function ScopeCheck({ body }: { body: string }) {
  const { cases, notes } = useMemo(() => parseScope(body), [body])
  const [filter, setFilter] = useState<'all' | 'in' | 'out'>('all')
  const counts = {
    all: cases.length,
    in: cases.filter((c) => c.verdict === 'in').length,
    out: cases.filter((c) => c.verdict === 'out').length,
  }
  const shown = filter === 'all' ? cases : cases.filter((c) => c.verdict === filter)

  if (cases.length === 0) return <DocumentView markdown={body} />

  return (
    <div className="flex flex-col gap-3">
      <div role="group" aria-label="Filter cases" className="flex gap-1.5">
        {(['all', 'in', 'out'] as const).map((key) => (
          <button
            key={key}
            onClick={() => setFilter(key)}
            aria-pressed={filter === key}
            className={`min-h-[28px] rounded-md border px-[10px] text-[13px] transition-colors ${
              filter === key
                ? 'border-accent-500 bg-accent-100 text-accent-800'
                : 'border-border text-muted-foreground hover:bg-accent-100/50'
            }`}
          >
            {key === 'all' ? 'All' : key === 'in' ? 'In' : 'Out'} {counts[key]}
          </button>
        ))}
      </div>
      <ul className="flex flex-col divide-y divide-divider">
        {shown.map((c, i) => (
          <li key={i} className="flex items-start gap-3 py-[10px]">
            <span
              className={`mt-[3px] inline-flex min-w-[38px] shrink-0 justify-center rounded px-1.5 py-px text-[12px] font-medium ${
                c.verdict === 'in'
                  ? 'bg-accent-100 text-accent-800'
                  : c.verdict === 'out'
                    ? 'bg-ink-15/60 text-ink-70'
                    : 'text-muted-foreground'
              }`}
            >
              {c.verdict === 'in' ? 'In' : c.verdict === 'out' ? 'Out' : '—'}
            </span>
            <div className="min-w-0 text-[15px] leading-[1.6]">
              <span className="font-medium">{inline(c.name.replace(/\*\*/g, ''))}</span>
              {c.reason && <span className="text-ink-70"> — {inline(c.reason)}</span>}
            </div>
          </li>
        ))}
      </ul>
      {notes && (
        <div className="text-[14px] text-muted-foreground">
          <DocumentView markdown={notes} />
        </div>
      )}
    </div>
  )
}

// --- collapsible sections ------------------------------------------------------

function Disclosure({
  title,
  meta,
  open,
  onToggle,
  level,
  yourSide,
  children,
}: {
  title: string
  meta?: string
  open: boolean
  onToggle: () => void
  level: 2 | 3
  yourSide: 'gov' | 'opp' | null
  children: React.ReactNode
}) {
  const [explaining, setExplaining] = useState(false)
  const explainer = explainerFor(title, yourSide)
  const indent = level === 2 ? 'pl-[26px]' : 'pl-6'
  return (
    <div className={level === 2 ? 'border-b border-divider last:border-b-0' : ''}>
      <div className="flex items-center gap-1">
        <button
          onClick={onToggle}
          aria-expanded={open}
          className={`group flex min-w-0 flex-1 items-center gap-2 text-left ${
            level === 2 ? 'py-[14px] text-[19px]' : 'py-[9px] text-[16px] text-ink-70'
          }`}
        >
          <ChevronRight
            size={level === 2 ? 18 : 16}
            className={`shrink-0 text-muted-foreground transition-transform ${open ? 'rotate-90' : ''}`}
          />
          <span className="min-w-0 group-hover:text-foreground">{title}</span>
          {meta && (
            <span className="ml-auto shrink-0 pl-2 text-[13px] text-muted-foreground">{meta}</span>
          )}
        </button>
        {explainer && (
          <button
            onClick={() => setExplaining((e) => !e)}
            aria-expanded={explaining}
            aria-label={`What is ${title}?`}
            title={`What is ${title}?`}
            className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full transition-colors hover:bg-accent-100 hover:text-accent-800 ${
              explaining ? 'bg-accent-100 text-accent-800' : 'text-muted-foreground'
            }`}
          >
            <Info size={15} strokeWidth={1.75} />
          </button>
        )}
      </div>
      {explainer && explaining && (
        <div
          className={`${indent} mb-3 rounded-md bg-accent-100/60 py-[10px] pr-3 text-[13.5px] leading-[1.55] text-ink-70`}
        >
          <p className="pl-3">{explainer.summary}</p>
          {explainer.details && (
            <ul className="mt-2 flex flex-col gap-1 pl-3">
              {explainer.details.map((line, i) =>
                i === 0 ? (
                  <li key={i} className="font-medium text-foreground">
                    {line}
                  </li>
                ) : (
                  <li key={i} className="flex gap-2">
                    <span aria-hidden className="text-muted-foreground">
                      ·
                    </span>
                    <span>{line}</span>
                  </li>
                ),
              )}
            </ul>
          )}
        </div>
      )}
      {open && <div className={level === 2 ? 'pb-5 pl-[26px]' : 'pb-3 pl-6'}>{children}</div>}
    </div>
  )
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

export function Stage1View({
  markdown,
  streaming = false,
  position = null,
}: {
  markdown: string
  streaming?: boolean
  /** The user's bench, so the side sections can say which one is theirs. */
  position?: string | null
}) {
  const yourSide = position ? (position === 'OG' || position === 'CG' ? 'gov' : 'opp') : null
  const parsed = useMemo(() => parse(markdown), [markdown])
  // Only what the user has toggled; everything else follows the defaults.
  const [toggled, setToggled] = useState<Record<string, boolean>>({})

  // Everything starts closed: the document reads as its list of categories
  // and seed counts until you open one.
  const defaultOpen = (_key: string) => false
  const lastKey = (() => {
    const s = parsed.sections.at(-1)
    if (!s) return ''
    const p = s.passes.at(-1)
    return p ? `${s.title}/${p.title}` : s.title
  })()
  const isOpen = (key: string) =>
    // Whatever is being written right now stays visible.
    (streaming && (key === lastKey || lastKey.startsWith(key + '/'))) ||
    (toggled[key] ?? defaultOpen(key))
  const toggle = (key: string) => setToggled((t) => ({ ...t, [key]: !isOpen(key) }))

  const allKeys = parsed.sections.flatMap((s) => [s.title, ...s.passes.map((p) => `${s.title}/${p.title}`)])
  const setAll = (open: boolean) => setToggled(Object.fromEntries(allKeys.map((k) => [k, open])))

  return (
    <div className="flex flex-col">
      <div className="mb-1 flex items-center gap-3 text-[13px]">
        {parsed.countLine && (
          <div className="min-w-0 flex-1 text-muted-foreground">{inline(parsed.countLine)}</div>
        )}
        <div className="ml-auto flex shrink-0 gap-3">
          <button onClick={() => setAll(true)} className="text-accent-700 hover:underline">
            Expand all
          </button>
          <button onClick={() => setAll(false)} className="text-accent-700 hover:underline">
            Collapse all
          </button>
        </div>
      </div>

      {parsed.preamble && <DocumentView markdown={parsed.preamble} />}

      {parsed.sections.map((s) => {
        const seeds = seedCount(s.body) + s.passes.reduce((n, p) => n + seedCount(p.body), 0)
        const scope = isScope(s.title)
        const meta = scope
          ? plural(parseScope(s.body).cases.length, 'case')
          : seeds
            ? plural(seeds, 'seed')
            : undefined
        return (
          <Disclosure
            key={s.title}
            yourSide={yourSide}
            level={2}
            title={s.title}
            meta={meta}
            open={isOpen(s.title)}
            onToggle={() => toggle(s.title)}
          >
            {s.body.trim() &&
              (scope ? <ScopeCheck body={s.body} /> : <DocumentView markdown={s.body} />)}
            {s.passes.map((p) => {
              const key = `${s.title}/${p.title}`
              const n = seedCount(p.body)
              return (
                <Disclosure
                  key={key}
                  yourSide={yourSide}
                  level={3}
                  title={p.title}
                  meta={isScope(p.title) ? undefined : n ? plural(n, 'seed') : 'none'}
                  open={isOpen(key)}
                  onToggle={() => toggle(key)}
                >
                  {isScope(p.title) ? <ScopeCheck body={p.body} /> : <DocumentView markdown={p.body} />}
                </Disclosure>
              )
            })}
          </Disclosure>
        )
      })}

      {parsed.closingLine && (
        <div className="mt-4 text-[15px]">{inline(parsed.closingLine)}</div>
      )}
    </div>
  )
}

/** Stage 1 documents that have the expected `##` sections get the structured view. */
export function hasStage1Shape(markdown: string): boolean {
  return /^##\s+\S/m.test(markdown)
}
