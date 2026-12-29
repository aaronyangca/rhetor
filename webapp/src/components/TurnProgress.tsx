import { ChevronRight } from 'lucide-react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { LiveTurn } from '../lib/types'
import { ThinkingDots } from './ThinkingDots'

/**
 * What an in-flight turn is doing, instead of a bare "working…".
 *
 * The step label comes from the server (`status`: "Searching the web", "Read 12
 * sources — reuters.com, …", "Thinking", "Writing the document", "Editing the
 * document"). Under it, the model's own thinking streams in a small window
 * that follows the newest line. It can be hidden; that choice is remembered.
 *
 * While the reply itself is being written, the reply is the progress, so the
 * panel steps aside (`replyShowing`) and only reappears for steps that come
 * after it, like applying edits.
 */

const HIDE_KEY = 'rhetor.hideThinking'

function readHidden(): boolean {
  try {
    return localStorage.getItem(HIDE_KEY) === '1'
  } catch {
    return false
  }
}

/** Seconds since `startedAt` (the turn's real start, which survives switching
 *  motions and reloading); falls back to when this panel appeared. */
function useElapsed(startedAt: number): number {
  const [mounted] = useState(() => Date.now())
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])
  return Math.max(0, Math.floor((now - (startedAt || mounted)) / 1000))
}

/** Thinking as it streams has stray blank runs and trailing newlines, which
 *  left an empty strip to scroll into at the bottom of the box. */
function tidy(text: string): string {
  return text.replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim()
}

function formatElapsed(s: number): string {
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
}

export function TurnProgress({
  live,
  fallback,
  replyShowing,
}: {
  live: LiveTurn | null
  /** Label before the server has said anything. */
  fallback: string
  replyShowing: boolean
}) {
  const elapsed = useElapsed(live?.startedAt ?? 0)
  const [hidden, setHidden] = useState(readHidden)
  const box = useRef<HTMLDivElement>(null)
  const status = live?.status || fallback
  const thinking = tidy(live?.thinking ?? '')

  // Follow the newest thinking, like a terminal.
  useLayoutEffect(() => {
    const el = box.current
    if (el) el.scrollTop = el.scrollHeight
  }, [thinking, hidden])

  const toggle = () => {
    setHidden((h) => {
      try {
        localStorage.setItem(HIDE_KEY, h ? '0' : '1')
      } catch {
        /* per-browser nicety only */
      }
      return !h
    })
  }

  if (replyShowing && (!live?.status || live.status === 'Writing the reply')) return null

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-[13px] text-muted-foreground">
        <span className="min-w-0 italic">
          <ThinkingDots>{status}</ThinkingDots>
        </span>
        <span className="shrink-0 text-[12px] text-ink-58 tabular-nums">{formatElapsed(elapsed)}</span>
        {thinking && !replyShowing && (
          <button
            onClick={toggle}
            aria-expanded={!hidden}
            className="ml-auto flex shrink-0 items-center gap-1 text-[12px] text-accent-700 hover:underline"
          >
            <ChevronRight size={13} className={`transition-transform ${hidden ? '' : 'rotate-90'}`} />
            {hidden ? 'Show thinking' : 'Hide thinking'}
          </button>
        )}
      </div>
      {thinking && !replyShowing && !hidden && (
        <div
          ref={box}
          aria-live="off"
          className="max-h-[11.5em] overflow-y-auto rounded-md border border-ink-15 bg-card px-3 py-2 text-[13px] leading-[1.6] whitespace-pre-wrap text-ink-70"
        >
          {thinking}
        </div>
      )}
    </div>
  )
}
