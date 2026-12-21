// Local Attention Layer, Desktop half — plain ESM, zero build step.
// Auto-reconciled from <hermes_home>/plugins/local-attention-layer/desktop/plugin.js.
//
// The engine runs in the gateway. This half shows it and steers it:
// - a slide meter under the composer (optional): how full the focused chat's window is, and its slides;
// - the Slide Window, opened on demand as a tab in the side panel (host.openWorkspace with the
//   tool-panel surface). In the redesigned shell it sits beside Overview, Files and Terminal and
//   hides when the side panel collapses; closing its tab closes only the tab. Classic opens it as a
//   tab in the main workspace;
// - a settings page (Settings → Plugins → Local Attention Layer), palette commands and a shortcut.
// There is no docked pane: Hermes turns a single-pane plugin off when that pane is closed.
//
// Look: the app's own components (SegmentedControl, Button, Badge, PanelMeta, PanelEmpty, ...) and its
// theme variables (var(--ui-*)), set in inline styles. The app's stylesheet holds only the utility
// classes the app's own source uses, so every class here is one of those, and no colour rides on a
// class. SDK names that newer desktops added are read from the namespace, so an older desktop loads.

import * as sdk from '@hermes/plugin-sdk'
import { PALETTE_AREA, haptic, host, useValue } from '@hermes/plugin-sdk'
import { createElement, useCallback, useEffect, useState } from 'react'

// Catalog rule 8: this file imports only '@hermes/plugin-sdk' and 'react'. These two helpers keep the
// automatic-runtime call shape (children inside props, optional key last) on top of createElement.
function jsx(type, props, key) {
  const { children, ...rest } = props || {}
  if (key !== undefined) rest.key = key
  if (children === undefined) return createElement(type, rest)
  return Array.isArray(children) ? createElement(type, rest, ...children) : createElement(type, rest, children)
}
const jsxs = jsx

const PLUGIN_ID = 'local-attention-layer'
const PLUGIN_NAME = 'Local Attention Layer'
const WINDOW_TITLE = 'Slide Window'
// host.openWorkspace id; the host names the tab's pane `plugin-workspace:<id>`.
const WINDOW_KEY = PLUGIN_ID
const WINDOW_PANE_ID = `plugin-workspace:${WINDOW_KEY}`
const TOGGLE_ID = `${PLUGIN_ID}.toggle-window`
const ICON = 'layers'
const POLL_MS = 4000
const FRAME_LINES = 40
const MAX_ACTIVITY = 8
const UNDERSIDE_AREA = (sdk.COMPOSER_AREAS && sdk.COMPOSER_AREAS.underside) || 'composer.underside'
const KEYBINDS_AREA = sdk.KEYBINDS_AREA || 'keybinds'
const SETTINGS_AREA = 'settings.plugins'
const SETTINGS_DEFAULTS = { meter: true, openAtStart: false, openedOnce: false }
// The mode a chat runs when none is saved: the engine's own default (DEFAULT_MODE in config.py).
const DEFAULT_MODE = 'active'
// Fixed for the life of the app, so the hooks that read it are called on every render or on none.
const CAN_WATCH_WINDOW = typeof host.paneVisibility === 'function'

// Theme colours, as inline styles.
const TONE = {
  primary: { color: 'var(--ui-text-primary)' },
  secondary: { color: 'var(--ui-text-secondary)' },
  muted: { color: 'var(--ui-text-tertiary)' },
  faint: { color: 'var(--ui-text-quaternary)' },
  warning: { color: 'var(--ui-status-warning)' },
}

// frames.jsonl codes, in words.
const SOURCE_WORDS = {
  threshold: 'past the line',
  command: 'by /slide now',
  window: 'from the Slide Window',
  palette: 'from the command palette',
  compress: 'by a compress request',
}
const TRUNCATION_WORDS = {
  tokens_fell_while_request_grew: 'billed tokens fell while the request grew',
  tokens_flat_while_request_grew: 'billed tokens held while the request grew',
  below_half: 'billed tokens fell below half',
}

function pickSessionId(storedId, runtimeId) {
  return storedId || runtimeId || ''
}

// Both stores are read on every render. `a() || b()` would skip the second hook whenever the first
// has a value, and React fails a component whose hook count changes between renders.
function useFocusedProfile() {
  const focusedProfile = useValue(host.state.focusedSessionProfile)
  const appProfile = useValue(host.state.profile)
  return focusedProfile || appProfile || 'default'
}

function readUsageNumbers(usage) {
  if (!usage || typeof usage !== 'object') {
    return { prompt: 0, contextLength: 0 }
  }
  const prompt = Number(
    usage.prompt_tokens ?? usage.last_prompt_tokens ?? usage.input_tokens ?? 0,
  )
  const contextLength = Number(usage.context_length ?? usage.contextLength ?? 0)
  return {
    prompt: Number.isFinite(prompt) ? prompt : 0,
    contextLength: Number.isFinite(contextLength) ? contextLength : 0,
  }
}

function formatNum(n) {
  const value = Number(n)
  if (!Number.isFinite(value) || value <= 0) return '0'
  return Math.round(value).toLocaleString()
}

function percent(part, whole) {
  return whole > 0 ? Math.min(100, Math.round((part / whole) * 100)) : 0
}

function plural(count, one, many) {
  return `${formatNum(count)} ${count === 1 ? one : many}`
}

// "3 min ago" through the app's own formatter; a clock time on a desktop without it.
function ago(seconds) {
  const value = Number(seconds)
  if (!Number.isFinite(value) || value <= 0) return ''
  if (typeof sdk.relativeTime === 'function') {
    try {
      return sdk.relativeTime(value * 1000)
    } catch {
      // fall through to the clock time
    }
  }
  return new Date(value * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

// Timers the host tracks, so a disabled or reloaded plugin leaves none running.
function every(ctx, fn, ms) {
  if (typeof ctx.setInterval === 'function') return ctx.setInterval(fn, ms)
  const id = setInterval(fn, ms)
  return () => clearInterval(id)
}

function later(ctx, fn, ms) {
  if (typeof ctx.setTimeout === 'function') return ctx.setTimeout(fn, ms)
  const id = setTimeout(fn, ms)
  return () => clearTimeout(id)
}

// The chat a palette command acts on: the one in focus. Requests never name a profile: ctx.rest goes
// to the backend of the profile Hermes scopes this plugin to, and the backend serves only that one.
function focusedTarget() {
  const state = host.state || {}
  const read = store => (store && typeof store.get === 'function' ? store.get() : undefined)
  return {
    sessionId: pickSessionId(read(state.focusedStoredSessionId), read(state.focusedSessionId)),
  }
}

function needsChat(target) {
  if (target.sessionId) return false
  host.notify({ kind: 'info', message: `${PLUGIN_NAME}: open a chat first. A slide applies to one chat.` })
  return true
}

async function armSlide(ctx, target, source) {
  if (needsChat(target)) return null
  try {
    const res = await ctx.rest('/slide', {
      method: 'POST',
      body: { session_id: target.sessionId, source },
    })
    haptic('tap')
    const dry = res && res.session && res.session.effective_mode === 'dry_run'
    host.notify({
      kind: 'info',
      message: dry
        ? `${PLUGIN_NAME}: a dry-run slide is armed for this chat's next call.`
        : `${PLUGIN_NAME}: this chat slides on its next call.`,
    })
    return res
  } catch (err) {
    host.notifyError(err, `${PLUGIN_NAME}: could not arm a slide`)
    return null
  }
}

async function setMode(ctx, target, next) {
  if (needsChat(target)) return null
  try {
    const res = await ctx.rest('/mode', {
      method: 'POST',
      body: { session_id: target.sessionId, mode: next },
    })
    haptic('tap')
    host.notify({
      kind: 'info',
      message: next === 'active'
        ? `${PLUGIN_NAME}: this chat is active. It slides when a request passes the line.`
        : `${PLUGIN_NAME}: this chat is in dry run. Its requests go out unchanged.`,
    })
    return res
  } catch (err) {
    host.notifyError(err, `${PLUGIN_NAME}: could not switch the mode`)
    return null
  }
}

async function switchMode(ctx, target) {
  if (needsChat(target)) return null
  try {
    const qs = new URLSearchParams({ session_id: target.sessionId })
    const status = await ctx.rest(`/status?${qs.toString()}`)
    const mode = (status && status.session && status.session.effective_mode) || (status && status.config && status.config.mode) || DEFAULT_MODE
    return setMode(ctx, target, mode === 'dry_run' ? 'active' : 'dry_run')
  } catch (err) {
    host.notifyError(err, `${PLUGIN_NAME}: could not read this chat's mode`)
    return null
  }
}

// Plugin preferences, kept in the SDK's per-plugin storage. Without storage (an older desktop) a
// change still applies until the app restarts.
function createSettings(ctx) {
  const storage = ctx.storage && typeof ctx.storage.get === 'function' ? ctx.storage : null
  const memory = {}
  const listeners = new Set()
  const get = key => {
    if (key in memory) return memory[key]
    const fallback = SETTINGS_DEFAULTS[key]
    const value = storage ? storage.get(key, fallback) : fallback
    return typeof value === 'boolean' ? value : fallback
  }
  const set = (key, value) => {
    memory[key] = Boolean(value)
    if (storage) storage.set(key, Boolean(value))
    listeners.forEach(fn => fn(key))
  }
  const subscribe = fn => {
    listeners.add(fn)
    return () => listeners.delete(fn)
  }
  return { get, set, subscribe, persistent: Boolean(storage) }
}

// One Slide Window per plugin load: closed -> open, open but hidden -> fronted, on screen -> closed.
function createSlideWindow(ctx) {
  let closeTab = null

  const shown = () => {
    if (!closeTab) return false
    if (!CAN_WATCH_WINDOW) return true
    try {
      return Boolean(host.paneVisibility(WINDOW_PANE_ID).get())
    } catch {
      return true
    }
  }

  const open = () => {
    if (typeof host.openWorkspace !== 'function') {
      host.notify({ kind: 'warning', message: `Update Hermes Desktop to open the ${WINDOW_TITLE}.` })
      return
    }
    if (closeTab) {
      if (typeof host.revealPane === 'function') host.revealPane(WINDOW_PANE_ID)
      return
    }
    const Icon = sdk.Codicon
    try {
      closeTab = host.openWorkspace(WINDOW_KEY, {
        title: WINDOW_TITLE,
        surface: 'tool-panel',
        minWidth: '20rem',
        tabLead: Icon ? () => createElement(Icon, { name: ICON, size: '0.8rem' }) : undefined,
        onClose: () => {
          closeTab = null
        },
        render: () => jsx(SlidePane, { ctx }),
      })
    } catch (err) {
      closeTab = null
      host.notifyError(err, `Could not open the ${WINDOW_TITLE}`)
    }
  }

  const close = () => {
    const fn = closeTab
    closeTab = null
    if (typeof fn === 'function') fn()
  }

  const toggle = () => {
    if (shown()) close()
    else open()
  }

  return { open, close, toggle }
}

// ---- small building blocks: the app's component when the desktop has it, a plain element if not ----

function iconOf(name, key, style) {
  const Icon = sdk.Codicon
  if (!Icon) return null
  return jsx('span', { className: 'inline-flex shrink-0', style, children: jsx(Icon, { name, size: '0.8rem' }) }, key)
}

function sectionLabel(text, key) {
  const Label = sdk.PanelSectionLabel
  if (Label) return jsx(Label, { children: text }, key)
  return jsx('div', { className: 'text-[0.6rem] font-medium uppercase tracking-wider', style: TONE.faint, children: text }, key)
}

function emptyState(title, description, key) {
  const Empty = sdk.PanelEmpty || sdk.EmptyState
  if (Empty) return jsx(Empty, { title, description, icon: ICON }, key)
  return jsxs(
    'div',
    {
      className: 'flex flex-col items-center gap-1 px-6 py-10 text-center',
      children: [
        jsx('div', { className: 'text-sm font-medium', style: TONE.primary, children: title }),
        jsx('div', { className: 'text-xs', style: TONE.muted, children: description }),
      ],
    },
    key,
  )
}

function metaList(rows, key) {
  const Meta = sdk.PanelMeta
  if (Meta) return jsx(Meta, { rows }, key)
  return jsx(
    'dl',
    {
      className: 'flex flex-col gap-1',
      children: rows.map(row =>
        jsxs('div', {
          className: 'flex gap-2',
          children: [jsx('dt', { style: TONE.muted, children: row.label }), jsx('dd', { style: TONE.secondary, children: row.value })],
        }, String(row.label)),
      ),
    },
    key,
  )
}

function badgeOf(text, variant, key) {
  const Badge = sdk.Badge
  if (Badge) return jsx(Badge, { variant, children: text }, key)
  return jsx('span', { style: TONE.warning, children: text }, key)
}

function actionButton(label, icon, onClick, disabled, key) {
  const Button = sdk.Button
  const children = [iconOf(icon, 'icon'), jsx('span', { children: label }, 'text')]
  if (Button) return jsx(Button, { type: 'button', variant: 'outline', size: 'sm', disabled, onClick, children }, key)
  return jsx('button', { type: 'button', className: 'inline-flex items-center gap-1 px-2 py-1', disabled, onClick, children }, key)
}

function modeSwitch(mode, onChange, disabled, key) {
  const options = [
    { id: 'active', label: 'Active' },
    { id: 'dry_run', label: 'Dry run' },
  ]
  const choose = id => {
    if (id !== mode) onChange(id)
  }
  const Segmented = sdk.SegmentedControl
  if (Segmented) return jsx(Segmented, { options, value: mode, onChange: choose, disabled, sizing: 'equal' }, key)
  return jsx(
    'div',
    {
      className: 'flex gap-1',
      role: 'radiogroup',
      children: options.map(option =>
        jsx('button', {
          type: 'button',
          role: 'radio',
          'aria-checked': option.id === mode,
          disabled,
          className: 'px-2 py-1',
          style: option.id === mode ? TONE.primary : TONE.muted,
          onClick: () => choose(option.id),
          children: option.label,
        }, option.id),
      ),
    },
    key,
  )
}

function fillBar(pct, linePct, over, key) {
  return jsxs(
    'div',
    {
      className: 'relative w-full',
      role: 'meter',
      'aria-label': 'Context window used',
      'aria-valuemin': 0,
      'aria-valuemax': 100,
      'aria-valuenow': pct,
      style: { height: '6px', borderRadius: '3px', background: 'var(--ui-bg-quaternary)' },
      children: [
        jsx('div', {
          style: {
            height: '100%',
            width: `${Math.max(1, pct)}%`,
            borderRadius: '3px',
            background: over ? 'var(--ui-status-warning)' : 'var(--ui-accent)',
          },
        }, 'fill'),
        linePct > 0
          ? jsx('div', {
              className: 'absolute',
              title: 'Slide line',
              style: { left: `${linePct}%`, top: '-3px', bottom: '-3px', width: '2px', borderRadius: '1px', background: 'var(--ui-text-tertiary)' },
            }, 'line')
          : null,
      ],
    },
    key,
  )
}

function noticeOf(icon, text, key) {
  return jsxs('div', {
    className: 'flex items-start gap-2',
    style: TONE.secondary,
    children: [iconOf(icon, 'icon', TONE.warning), jsx('span', { className: 'min-w-0', children: text }, 'text')],
  }, key)
}

// frames.jsonl lines, newest first, as readable rows. A frame line that only replays the frame is skipped.
function activityRows(frames) {
  const rows = []
  for (const line of frames) {
    if (!line || typeof line !== 'object') continue
    if (line.event === 'usage' && line.truncation_reason) {
      rows.push({ icon: 'warning', text: `Possible truncation · ${TRUNCATION_WORDS[line.truncation_reason] || line.truncation_reason}`, ts: line.ts, warn: true })
    } else if (line.event === 'usage') {
      rows.push({ icon: 'arrow-small-up', text: `Request · ${formatNum(line.prompt_tokens)} tokens${line.decision === 'over' ? ' · past the line' : ''}`, ts: line.ts })
    } else if (line.event === 'slide_armed') {
      rows.push({ icon: 'zap', text: `Slide armed · ${SOURCE_WORDS[line.source] || 'by request'}${line.shadow ? ' (dry run)' : ''}`, ts: line.ts })
    } else if (line.event === 'frame' && line.did_slide) {
      rows.push({ icon: ICON, text: `Slide #${line.slide_count || '?'} · ${plural(line.dropped_msg_count || 0, 'message', 'messages')} left on disk`, ts: line.ts, strong: true })
    } else if (line.event === 'slide_fetch') {
      rows.push({
        icon: 'file',
        text: line.success === false
          ? `Fetch failed · ${line.error || 'unknown error'}`
          : `Fetched ${line.tool_name || 'a row'} · ${formatNum(line.returned_chars)} of ${formatNum(line.total_chars)} chars`,
        ts: line.ts,
      })
    } else if (line.event === 'select_error') {
      rows.push({ icon: 'warning', text: 'Frame fallback · a bounded tail was sent', ts: line.ts })
    } else if (line.event === 'compress_requested') {
      rows.push({ icon: 'fold', text: 'Compress requested · a slide was armed', ts: line.ts })
    }
    if (rows.length >= MAX_ACTIVITY) break
  }
  return rows
}

function paneOf(children) {
  return jsx('div', { className: 'flex h-full min-h-0 flex-col gap-5 overflow-y-auto p-3 text-xs', children })
}

function sectionOf(key, children) {
  return jsx('section', { className: 'flex flex-col gap-2', children }, key)
}

// ---- the Slide Window -----------------------------------------------------------------------------

function SlidePane({ ctx }) {
  const runtimeSid = useValue(host.state.focusedSessionId)
  const storedSid = useValue(host.state.focusedStoredSessionId)
  const profile = useFocusedProfile()
  const usage = useValue(host.state.focusedUsage)
  const shown = CAN_WATCH_WINDOW ? useValue(host.paneVisibility(WINDOW_PANE_ID)) : true

  const sessionId = pickSessionId(storedSid, runtimeSid)
  const [statusData, setStatusData] = useState(null)
  const [frames, setFrames] = useState([])
  const [backendError, setBackendError] = useState(null)
  const [busy, setBusy] = useState(false)

  const refresh = useCallback(async () => {
    if (!sessionId) return
    const qs = new URLSearchParams({ session_id: sessionId })
    try {
      const [statusRes, framesRes] = await Promise.all([
        ctx.rest(`/status?${qs.toString()}`),
        ctx.rest(`/frames?${qs.toString()}&limit=${FRAME_LINES}`),
      ])
      setStatusData(statusRes || null)
      setFrames(Array.isArray(framesRes && framesRes.frames) ? framesRes.frames : [])
      setBackendError(null)
    } catch (err) {
      setBackendError(err instanceof Error ? err.message : String(err))
    }
  }, [ctx, profile, sessionId])

  // Poll only while the window is on screen; a turn's end refreshes at once.
  useEffect(() => {
    if (!shown || !sessionId) return undefined
    void refresh()
    const stopTimer = every(ctx, () => void refresh(), POLL_MS)
    const stopReady = ctx.onEvent('gateway.ready', () => void refresh())
    const stopTurns = ctx.onEvent('*', ev => {
      if (ev && (ev.type === 'turn.end' || ev.type === 'message.done' || ev.type === 'session.reset')) {
        void refresh()
      }
    })
    return () => {
      stopTimer()
      stopReady()
      stopTurns()
    }
  }, [ctx, refresh, shown, sessionId])

  if (!sessionId) {
    return paneOf([emptyState('No chat in focus', 'Open a chat to see its context window and its slides.', 'empty')])
  }
  const row = statusData && statusData.session
  if (!row) {
    if (backendError) {
      return paneOf([emptyState(`Can't reach the ${PLUGIN_NAME}`, `Its backend did not answer: ${backendError}`, 'offline')])
    }
    return paneOf([
      emptyState(
        'Not framed yet',
        `The ${PLUGIN_NAME} records this chat on its next request. If it stays empty, this agent's context engine is not local-attention-layer.`,
        'empty',
      ),
    ])
  }

  const target = { sessionId }
  const run = async action => {
    if (busy) return
    setBusy(true)
    try {
      await action()
      await refresh()
    } finally {
      setBusy(false)
    }
  }

  const config = (statusData && statusData.config) || {}
  const mode = row.effective_mode || config.mode || DEFAULT_MODE
  const dry = mode === 'dry_run'
  const live = readUsageNumbers(usage)
  const windowSize = row.context_length || live.contextLength || 0
  const tokens = row.last_prompt_tokens || live.prompt || 0
  const pct = percent(tokens, windowSize)
  const line = row.threshold_tokens || 0
  const linePct = windowSize > 0 && line > 0 ? Math.min(100, (line / windowSize) * 100) : 0
  const over = line > 0 && tokens > line
  const slides = (dry ? row.shadow_slide_count : row.slide_count) || 0
  const lastSlideAt = dry ? row.shadow_last_slide_at : row.last_slide_at
  const pending = Boolean(dry ? row.shadow_pending_slide : row.pending_slide)
  const cursor = dry ? row.shadow_cursor_uid : row.cursor_uid
  const latestFrame = frames.find(item => item && item.event === 'frame')

  const context = sectionOf('context', [
    sectionLabel(`This chat · ${(statusData && statusData.profile) || profile}`, 'label'),
    jsxs('div', {
      className: 'flex items-baseline justify-between gap-2',
      children: [
        jsx('span', { className: 'text-lg font-semibold tabular-nums', style: TONE.primary, children: `${pct}%` }, 'pct'),
        jsx('span', { className: 'tabular-nums', style: TONE.muted, children: `${formatNum(tokens)} of ${formatNum(windowSize)} tokens` }, 'tokens'),
      ],
    }, 'numbers'),
    fillBar(pct, linePct, over, 'bar'),
    jsx('span', {
      style: TONE.muted,
      children: line > 0
        ? `Slides when a request passes ${formatNum(line)} tokens (${Math.round(linePct)}%).`
        : 'The window size is not known yet.',
    }, 'caption'),
  ])

  const modeSection = sectionOf('mode', [
    sectionLabel('Mode', 'label'),
    modeSwitch(mode, next => void run(() => setMode(ctx, target, next)), busy, 'switch'),
    jsx('span', {
      style: TONE.muted,
      children: dry
        ? 'Logs the frame it would cut and sends every request unchanged.'
        : 'Past the line, each request carries a frame: the newest messages, and a header that points to the rest on disk.',
    }, 'about'),
    jsxs('div', {
      className: 'flex items-center gap-2',
      children: [
        actionButton(pending ? 'Slide armed' : 'Slide on next call', ICON, () => void run(() => armSlide(ctx, target, 'window')), busy || pending, 'slide'),
        pending ? badgeOf(dry ? 'Armed (dry run)' : 'Armed for the next call', 'warn', 'armed') : null,
      ],
    }, 'actions'),
  ])

  const facts = [
    { label: 'Slides', value: slides > 0 ? `${formatNum(slides)}${lastSlideAt ? ` · last ${ago(lastSlideAt)}` : ''}` : 'None yet' },
  ]
  if (cursor && latestFrame) {
    facts.push({ label: dry ? 'Would send' : 'Sending', value: `${formatNum(latestFrame.frame_msg_count)} of ${plural(latestFrame.full_msg_count || 0, 'message', 'messages')}` })
    facts.push({ label: 'On disk', value: `${formatNum(latestFrame.dropped_msg_count)} before the cursor` })
    if (latestFrame.stubbed_tool_count > 0) facts.push({ label: 'Stubs', value: plural(latestFrame.stubbed_tool_count, 'tool result', 'tool results') })
  }
  if (cursor) facts.push({ label: 'Cursor', value: jsx('span', { className: 'font-mono', children: String(cursor).slice(0, 12) }) })
  const frameSection = sectionOf('frame', [sectionLabel(dry ? 'Shadow frame' : 'Frame', 'label'), metaList(facts, 'facts')])

  const notices = []
  if (row.error_count > 0) {
    notices.push(noticeOf('warning', `The frame could not be built ${plural(row.error_count, 'time', 'times')}; those requests carried a bounded tail. Last error: ${row.last_error || 'unknown'}.`, 'errors'))
  }
  if (row.last_truncation_reason) {
    const when = ago(row.last_truncation_at)
    const what = TRUNCATION_WORDS[row.last_truncation_reason] || row.last_truncation_reason
    notices.push(noticeOf('warning', `Possible provider truncation${when ? ` ${when}` : ''}: ${what}. This clears after three clean requests.`, 'truncation'))
  }
  if (backendError) {
    notices.push(noticeOf('debug-disconnect', `Live data paused: ${backendError}`, 'offline'))
  }

  const rows = activityRows(frames)
  const activity = sectionOf('activity', [
    sectionLabel('Recent activity', 'label'),
    rows.length === 0
      ? jsx('span', { style: TONE.muted, children: 'No activity yet.' }, 'none')
      : jsx('ul', {
          className: 'flex flex-col gap-1.5',
          children: rows.map((item, idx) =>
            jsxs('li', {
              className: 'flex items-center gap-2',
              children: [
                iconOf(item.icon, 'icon', item.warn ? TONE.warning : TONE.muted),
                jsx('span', { className: 'min-w-0 flex-1 truncate', style: item.strong ? TONE.primary : TONE.secondary, children: item.text }, 'text'),
                jsx('span', { className: 'shrink-0 tabular-nums', style: TONE.faint, children: ago(item.ts) }, 'time'),
              ],
            }, `${item.ts || idx}-${idx}`),
          ),
        }, 'list'),
  ])

  return paneOf([
    context,
    modeSection,
    frameSection,
    notices.length > 0 ? sectionOf('notices', notices) : null,
    activity,
  ])
}

// Under the composer: this chat's fill and slides. Shown only for a chat the engine has seen.
function SlideMeter({ ctx, slideWindow }) {
  const runtimeSid = useValue(host.state.focusedSessionId)
  const storedSid = useValue(host.state.focusedStoredSessionId)
  const profile = useFocusedProfile()
  const usage = useValue(host.state.focusedUsage)
  const windowShown = CAN_WATCH_WINDOW ? useValue(host.paneVisibility(WINDOW_PANE_ID)) : false
  const sessionId = pickSessionId(storedSid, runtimeSid)
  const [status, setStatus] = useState(null)

  useEffect(() => {
    if (!sessionId) {
      setStatus(null)
      return undefined
    }
    let active = true
    const qs = new URLSearchParams({ session_id: sessionId })
    ctx
      .rest(`/status?${qs.toString()}`)
      .then(res => {
        if (active) setStatus(res || null)
      })
      .catch(() => {
        if (active) setStatus(null)
      })
    return () => {
      active = false
    }
  }, [ctx, profile, sessionId, usage])

  const row = status && status.session
  if (!row || !(row.context_length > 0)) return null

  const mode = row.effective_mode || (status.config && status.config.mode) || DEFAULT_MODE
  const tokens = row.last_prompt_tokens || readUsageNumbers(usage).prompt || 0
  const pct = percent(tokens, row.context_length)
  const slides = (mode === 'dry_run' ? row.shadow_slide_count : row.slide_count) || 0
  const parts = [`${pct}%`]
  if (slides > 0) parts.push(`${slides} ${slides === 1 ? 'slide' : 'slides'}`)
  if (mode === 'dry_run') parts.push('dry run')
  const label = parts.join(' · ')
  const line = row.threshold_tokens > 0 ? ` It slides past ${formatNum(row.threshold_tokens)}.` : ''
  const tip = `${PLUGIN_NAME}: this chat's last request was ${formatNum(tokens)} of ${formatNum(row.context_length)} tokens (${pct}%).${line} Click to ${windowShown ? 'hide' : 'show'} the ${WINDOW_TITLE}.`

  const Button = sdk.Button
  const Tip = sdk.Tip
  const content = [iconOf(ICON, 'icon'), jsx('span', { className: 'tabular-nums', children: label }, 'label')]
  const onClick = () => {
    haptic('tap')
    slideWindow.toggle()
  }
  const button = Button
    ? jsx(Button, { type: 'button', variant: 'ghost', size: 'xs', 'aria-label': tip, 'aria-pressed': windowShown, style: TONE.muted, onClick, children: content })
    : jsx('button', { type: 'button', title: tip, 'aria-pressed': windowShown, className: 'inline-flex items-center gap-1', style: TONE.muted, onClick, children: content })
  return Tip ? jsx(Tip, { label: tip, children: button }) : button
}

function SettingsPage({ settings }) {
  const [meter, setMeter] = useState(() => settings.get('meter'))
  const [openAtStart, setOpenAtStart] = useState(() => settings.get('openAtStart'))
  const Toggle = sdk.ToggleRow

  const rowFor = (key, label, description, checked, setLocal) => {
    const onChange = on => {
      setLocal(on)
      settings.set(key, on)
    }
    if (Toggle) return jsx(Toggle, { id: `${PLUGIN_ID}-${key}`, label, description, checked, onChange }, key)
    return jsxs(
      'label',
      {
        className: 'flex items-start gap-2 py-2',
        children: [
          jsx('input', { type: 'checkbox', checked, onChange: event => onChange(event.target.checked) }),
          jsxs('span', { children: [jsx('span', { children: label }), jsx('span', { className: 'block', style: TONE.muted, children: description })] }),
        ],
      },
      key,
    )
  }

  return jsxs('div', {
    className: 'flex flex-col',
    children: [
      rowFor(
        'meter',
        'Slide meter under the composer',
        "Shows how full this chat's context window is and how many slides it has taken. Click it to show or hide the Slide Window.",
        meter,
        setMeter,
      ),
      rowFor(
        'openAtStart',
        'Open the Slide Window when Hermes starts',
        'Adds the Slide Window to the side panel at launch. It also opens from the meter, the command palette or its shortcut, which you can change under Keybinds.',
        openAtStart,
        setOpenAtStart,
      ),
    ],
  })
}

export default {
  id: PLUGIN_ID,
  name: PLUGIN_NAME,
  defaultEnabled: true,
  register(ctx) {
    const settings = createSettings(ctx)
    const slideWindow = createSlideWindow(ctx)
    let disposed = false

    ctx.registerMany([
      {
        id: 'palette-toggle-window',
        area: PALETTE_AREA,
        data: {
          id: TOGGLE_ID,
          label: `${PLUGIN_NAME}: Toggle ${WINDOW_TITLE}`,
          keywords: ['slide', 'attention', 'context', 'window', 'frame', 'side panel'],
          run: slideWindow.toggle,
        },
      },
      {
        id: 'palette-slide-now',
        area: PALETTE_AREA,
        data: {
          id: `${PLUGIN_ID}.slide-now`,
          label: `${PLUGIN_NAME}: Slide this chat on its next call`,
          keywords: ['slide', 'now', 'cut', 'attention', 'context'],
          run: () => void armSlide(ctx, focusedTarget(), 'palette'),
        },
      },
      {
        id: 'palette-switch-mode',
        area: PALETTE_AREA,
        data: {
          id: `${PLUGIN_ID}.switch-mode`,
          label: `${PLUGIN_NAME}: Switch this chat between active and dry run`,
          keywords: ['slide', 'mode', 'active', 'dry run', 'attention'],
          run: () => void switchMode(ctx, focusedTarget()),
        },
      },
      {
        id: 'keybind-toggle-window',
        area: KEYBINDS_AREA,
        data: {
          id: TOGGLE_ID,
          label: `Toggle ${WINDOW_TITLE}`,
          defaults: ['mod+alt+l'],
          run: slideWindow.toggle,
        },
      },
    ])

    // The meter follows its switch on the settings page.
    let disposeMeter = null
    const syncMeter = () => {
      const want = settings.get('meter')
      if (want && !disposeMeter) {
        disposeMeter = ctx.register({
          id: 'slide-meter',
          area: UNDERSIDE_AREA,
          render: () => jsx(SlideMeter, { ctx, slideWindow }),
        })
      } else if (!want && disposeMeter) {
        const dispose = disposeMeter
        disposeMeter = null
        if (typeof dispose === 'function') dispose()
      }
    }
    syncMeter()
    const stopSettings = settings.subscribe(key => {
      if (key === 'meter') syncMeter()
    })

    const page = { id: 'settings', title: PLUGIN_NAME, icon: ICON, render: () => jsx(SettingsPage, { settings }) }
    if (typeof ctx.registerSettingsPage === 'function') {
      ctx.registerSettingsPage(page)
    } else {
      ctx.register({ id: page.id, area: SETTINGS_AREA, title: page.title, render: page.render, data: { icon: page.icon } })
    }

    // The first load after the plugin is turned on shows the Slide Window once. It needs storage to
    // remember that it did: without it, every launch would look like the first. A Desktop that cannot
    // open the window is left alone, so the first load still counts once it can.
    const firstLoad = settings.persistent && typeof host.openWorkspace === 'function' && !settings.get('openedOnce')
    if (firstLoad) settings.set('openedOnce', true)

    if (firstLoad || settings.get('openAtStart')) {
      later(ctx, () => {
        if (!disposed) slideWindow.open()
      }, 0)
    }

    if (typeof ctx.onDispose === 'function') {
      ctx.onDispose(() => {
        disposed = true
        stopSettings()
        slideWindow.close()
      })
    }
  },
}
