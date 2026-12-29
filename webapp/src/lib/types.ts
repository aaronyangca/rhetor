export type Position = 'OG' | 'OO' | 'CG' | 'CO'
export type Provider = 'openai' | 'anthropic' | 'gemini' | 'openrouter'
export type Stage = 1 | 2 | 3

export interface User {
  id: string
  email: string
  isAdmin: boolean
  createdAt: string
}

export interface ChatMessage {
  id: string
  stage: Stage
  role: 'user' | 'assistant'
  content: string
  createdAt: string
}

export interface ModelOption {
  id: string
  label: string
  blurb: string
  /** False for models a free API key cannot reach. */
  freeTier: boolean
}

export interface ProviderModels {
  default: string
  models: ModelOption[]
}

export type ModelCatalogue = Record<Provider, ProviderModels>

/** What the sidebar needs — no documents or messages. */
export interface MotionSummary {
  id: string
  title: string
  /** Null until the user's first reply names the motion and position. */
  position: Position | null
  provider: Provider
  /** The user's explicit choice — null until they pick one from the workspace. */
  model: string | null
  /** Always names the model that will actually run (the choice, or the default). */
  modelLabel: string
  currentStage: Stage
  createdAt: string
  updatedAt: string
}

/** The full motion, for the open workspace. */
/** A turn still running on the server — e.g. one started before a reload. */
export interface GenerationProgress {
  kind: 'turn' | 'advance'
  stage: Stage
  /** Partial text so far; empty when another server process is running it. */
  reply: string
  document: string
  /** The tail of the model's visible thinking so far. */
  thinking: string
  /** What it is doing right now, e.g. "Searching the web", "Thinking". */
  status: string
  /** How long it has been running, measured on the server. */
  elapsedMs: number
}

/** One field of an in-flight turn. `status` replaces; the rest append. */
export type StreamField = 'reply' | 'document' | 'thinking' | 'status'

/** An in-flight turn as the workspace shows it. */
export interface LiveTurn {
  reply: string
  document: string
  thinking: string
  status: string
  /** When the turn began, in this browser's clock (ms). 0 if unknown. */
  startedAt: number
}

export const EMPTY_LIVE_TURN: LiveTurn = {
  reply: '',
  document: '',
  thinking: '',
  status: '',
  startedAt: 0,
}

/** A turn this page just started. */
export const freshLiveTurn = (): LiveTurn => ({ ...EMPTY_LIVE_TURN, startedAt: Date.now() })

/** A turn running on the server, as a poll reports it. Keeps the start time
 *  already known, so the timer doesn't jitter or restart between polls. */
export function liveTurnFrom(gen: GenerationProgress, prev: LiveTurn | null): LiveTurn {
  return {
    reply: gen.reply,
    document: gen.document,
    thinking: gen.thinking ?? '',
    status: gen.status ?? '',
    startedAt: prev?.startedAt || Date.now() - (gen.elapsedMs ?? 0),
  }
}

export function applyDelta(prev: LiveTurn, field: StreamField, text: string): LiveTurn {
  if (field === 'status') return { ...prev, status: text }
  if (field !== 'reply' && field !== 'document' && field !== 'thinking') return prev
  return { ...prev, [field]: prev[field] + text }
}

export interface Motion extends MotionSummary {
  motionText: string | null
  stageDocs: Record<'1' | '2' | '3', string | null>
  messages: ChatMessage[]
  generation: GenerationProgress | null
  /** Why the last turn failed, if no page was connected to hear it. Shown once. */
  generationError: string | null
}

export interface ApiKeyState {
  connected: boolean
  masked: string | null
}

export type ApiKeys = Record<Provider, ApiKeyState>

export const PROVIDERS: Provider[] = ['openai', 'anthropic', 'gemini', 'openrouter']

export const PROVIDER_LABELS: Record<Provider, string> = {
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  gemini: 'Google Gemini',
  openrouter: 'OpenRouter',
}

/** Placeholder text for the key field. Google issues both `AIza...` and the
 *  newer `AQ...` keys, and both are accepted. */
export const PROVIDER_KEY_HINT: Record<Provider, string> = {
  openai: 'sk-…',
  anthropic: 'sk-ant-…',
  gemini: 'AIza… or AQ…',
  openrouter: 'sk-or-…',
}

export const POSITION_LABELS: Record<Position, string> = {
  OG: 'Opening Government',
  OO: 'Opening Opposition',
  CG: 'Closing Government',
  CO: 'Closing Opposition',
}
