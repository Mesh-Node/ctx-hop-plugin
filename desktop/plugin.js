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
// SDK names that newer desktops added are read from the namespace, so an older desktop still loads.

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
const UNDERSIDE_AREA = (sdk.COMPOSER_AREAS && sdk.COMPOSER_AREAS.underside) || 'composer.underside'
const KEYBINDS_AREA = sdk.KEYBINDS_AREA || 'keybinds'
const SETTINGS_AREA = 'settings.plugins'
const SETTINGS_DEFAULTS = { meter: true, openAtStart: false }
// Fixed for the life of the app, so the hook below is called on every render or on none.
const CAN_WATCH_WINDOW = typeof host.paneVisibility === 'function'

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
  if (!Number.isFinite(n) || n <= 0) return '0'
  return Math.round(n).toLocaleString()
}

function percent(part, whole) {
  return whole > 0 ? Math.min(100, Math.round((part / whole) * 100)) : 0
}

// The chat a palette command acts on: the one in focus.
function focusedTarget() {
  const state = host.state || {}
  const read = store => (store && typeof store.get === 'function' ? store.get() : undefined)
  return {
    sessionId: pickSessionId(read(state.focusedStoredSessionId), read(state.focusedSessionId)),
    profile: read(state.focusedSessionProfile) || read(state.profile) || 'default',
  }
}

function needsChat(target) {
  if (target.sessionId) return false
  host.notify({ kind: 'info', message: `${PLUGIN_NAME}: open a chat first. A slide applies to one chat.` })
  return true
}

async function armSlide(ctx, target) {
  if (needsChat(target)) return null
  try {
    const res = await ctx.rest('/slide', {
      method: 'POST',
      body: { profile: target.profile, session_id: target.sessionId },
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

async function switchMode(ctx, target, currentMode) {
  if (needsChat(target)) return null
  try {
    let mode = currentMode
    if (!mode) {
      const qs = new URLSearchParams({ profile: target.profile, session_id: target.sessionId })
      const status = await ctx.rest(`/status?${qs.toString()}`)
      mode = (status && status.session && status.session.effective_mode) || (status && status.config && status.config.mode) || 'dry_run'
    }
    const next = mode === 'dry_run' ? 'active' : 'dry_run'
    const res = await ctx.rest('/mode', {
      method: 'POST',
      body: { profile: target.profile, session_id: target.sessionId, mode: next },
    })
    haptic('tap')
    host.notify({
      kind: 'info',
      message: next === 'active'
        ? `${PLUGIN_NAME}: this chat is active. It slides when it reaches the line.`
        : `${PLUGIN_NAME}: this chat is in dry run. Its requests go out unchanged.`,
    })
    return res
  } catch (err) {
    host.notifyError(err, `${PLUGIN_NAME}: could not switch the mode`)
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
  return { get, set, subscribe }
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

function SlidePane({ ctx }) {
  const runtimeSid = useValue(host.state.focusedSessionId)
  const storedSid = useValue(host.state.focusedStoredSessionId)
  const profile = useFocusedProfile()
  const usage = useValue(host.state.focusedUsage)
  const gateway = useValue(host.state.gateway)

  const sessionId = pickSessionId(storedSid, runtimeSid)
  const [statusData, setStatusData] = useState(null)
  const [frames, setFrames] = useState([])
  const [backendError, setBackendError] = useState(null)
  const [busyAction, setBusyAction] = useState(false)

  const refresh = useCallback(async () => {
    const qs = new URLSearchParams()
    if (profile) qs.set('profile', profile)
    if (sessionId) qs.set('session_id', sessionId)
    try {
      const [statusRes, framesRes] = await Promise.all([
        ctx.rest(`/status?${qs.toString()}`),
        ctx.rest(`/frames?${qs.toString()}&limit=12`),
      ])
      setStatusData(statusRes)
      setFrames(Array.isArray(framesRes?.frames) ? framesRes.frames : [])
      setBackendError(null)
    } catch (err) {
      setBackendError(err instanceof Error ? err.message : 'Backend unavailable')
    }
  }, [ctx, profile, sessionId])

  useEffect(() => {
    void refresh()
    const timer = setInterval(() => void refresh(), POLL_MS)
    const unsubReady = ctx.onEvent('gateway.ready', () => void refresh())
    const unsubAll = ctx.onEvent('*', ev => {
      if (ev && (ev.type === 'turn.end' || ev.type === 'message.done' || ev.type === 'session.reset')) {
        void refresh()
      }
    })
    return () => {
      clearInterval(timer)
      unsubReady()
      unsubAll()
    }
  }, [ctx, refresh])

  const liveUsage = readUsageNumbers(usage)
  const sessionRow = statusData?.session || null
  const cfg = statusData?.config || { mode: 'dry_run', ratio_num: 4, ratio_den: 5 }
  const mode = sessionRow?.effective_mode || cfg.mode || 'dry_run'
  const contextLength = sessionRow?.context_length || liveUsage.contextLength || 0
  const peakTokens = sessionRow?.peak_prompt_tokens || liveUsage.prompt || 0
  const threshold = contextLength > 0 ? Math.floor((contextLength * (cfg.ratio_num || 4)) / (cfg.ratio_den || 5)) : 0
  const pct = contextLength > 0 ? Math.min(100, Math.round((peakTokens / contextLength) * 1000) / 10) : 0
  const cursorUid = mode === 'dry_run' ? sessionRow?.shadow_cursor_uid : sessionRow?.cursor_uid
  const slides = mode === 'dry_run' ? (sessionRow?.shadow_slide_count || 0) : (sessionRow?.slide_count || 0)
  const target = { sessionId, profile }

  const runAction = async action => {
    if (!sessionId || busyAction) return
    setBusyAction(true)
    try {
      await action()
      await refresh()
    } finally {
      setBusyAction(false)
    }
  }

  const barColor = pct > 80 ? 'bg-amber-500' : pct >= 65 ? 'bg-sky-500' : 'bg-emerald-500'

  return jsxs('div', {
    className: 'flex h-full flex-col gap-3 overflow-y-auto p-3 text-xs',
    children: [
      jsxs('div', {
        className: 'flex items-center justify-between gap-2',
        children: [
          jsxs('div', {
            className: 'flex flex-col',
            children: [
              jsx('span', { className: 'font-semibold text-sm', children: WINDOW_TITLE }),
              jsx('span', {
                className: 'text-(--ui-text-tertiary)',
                children: `profile: ${profile} · gateway: ${gateway}`,
              }),
            ],
          }),
          jsx('span', {
            className:
              mode === 'active'
                ? 'rounded px-2 py-0.5 font-medium bg-emerald-500/15 text-emerald-400'
                : 'rounded px-2 py-0.5 font-medium bg-amber-500/15 text-amber-400',
            children: mode === 'active' ? 'ACTIVE' : 'DRY RUN',
          }),
        ],
      }),

      jsxs('div', {
        className: 'flex flex-col gap-1.5 rounded border border-current/15 p-2.5',
        children: [
          jsxs('div', {
            className: 'flex items-center justify-between',
            children: [
              jsx('span', { className: 'text-(--ui-text-secondary)', children: 'Peak / Window (80% cut)' }),
              jsx('span', {
                className: 'font-mono',
                children: contextLength > 0
                  ? `${formatNum(peakTokens)} / ${formatNum(contextLength)} (${pct}%)`
                  : `${formatNum(peakTokens)} tokens`,
              }),
            ],
          }),
          jsx('div', {
            className: 'h-2 w-full overflow-hidden rounded bg-current/10',
            children: jsx('div', {
              className: `h-full transition-all ${barColor}`,
              style: { width: `${Math.max(2, Math.min(100, pct))}%` },
            }),
          }),
          jsxs('div', {
            className: 'flex items-center justify-between text-[0.6875rem] text-(--ui-text-tertiary)',
            children: [
              jsx('span', { children: threshold > 0 ? `cut > ${formatNum(threshold)}` : 'window unknown' }),
              jsx('span', { children: `slides: ${slides}` }),
            ],
          }),
        ],
      }),

      sessionRow?.last_truncation_reason
        ? jsx('div', {
            className: 'rounded border border-red-500/40 bg-red-500/10 p-2 text-red-300',
            children: `Truncation warning: ${sessionRow.last_truncation_reason}`,
          })
        : null,

      sessionRow?.error_count > 0
        ? jsx('div', {
            className: 'rounded border border-amber-500/40 bg-amber-500/10 p-2 text-amber-300',
            children: `Frame fallback (${sessionRow.error_count}): ${sessionRow.last_error || 'unknown error'}`,
          })
        : null,

      backendError
        ? jsx('div', {
            className: 'rounded border border-current/15 p-2 text-(--ui-text-tertiary)',
            children: `Backend telemetry unavailable (${backendError}). Showing live host usage.`,
          })
        : null,

      jsxs('div', {
        className: 'flex flex-col gap-1 text-[0.6875rem] text-(--ui-text-tertiary)',
        children: [
          jsx('div', { className: 'truncate font-mono', children: `session: ${sessionId || 'none'}` }),
          jsx('div', { className: 'truncate font-mono', children: `cursor: ${cursorUid || 'none'}` }),
        ],
      }),

      jsxs('div', {
        className: 'flex flex-wrap gap-2',
        children: [
          jsx('button', {
            type: 'button',
            disabled: !sessionId || busyAction || Boolean(backendError),
            onClick: () => void runAction(() => switchMode(ctx, target, mode)),
            className: 'rounded border border-current/20 px-2.5 py-1 hover:bg-current/10 disabled:opacity-40',
            children: mode === 'dry_run' ? 'Switch to Active' : 'Switch to Dry Run',
          }),
          jsx('button', {
            type: 'button',
            disabled: !sessionId || busyAction || Boolean(backendError),
            onClick: () => void runAction(() => armSlide(ctx, target)),
            className: 'rounded border border-current/20 px-2.5 py-1 hover:bg-current/10 disabled:opacity-40',
            children: mode === 'dry_run' ? 'Dry-run Slide' : 'Slide Next Call',
          }),
          jsx('button', {
            type: 'button',
            onClick: () => void refresh(),
            className: 'rounded border border-current/20 px-2.5 py-1 hover:bg-current/10',
            children: 'Refresh',
          }),
        ],
      }),

      jsxs('div', {
        className: 'flex flex-col gap-1.5',
        children: [
          jsx('div', { className: 'font-medium text-(--ui-text-secondary)', children: 'Recent Frame Log' }),
          frames.length === 0
            ? jsx('div', { className: 'text-(--ui-text-tertiary)', children: 'No frames logged yet.' })
            : jsx('ul', {
                className: 'flex flex-col gap-1',
                children: frames.map((item, idx) =>
                  jsxs(
                    'li',
                    {
                      className: 'rounded border border-current/10 px-2 py-1 font-mono text-[0.6875rem]',
                      children: [
                        jsxs('div', {
                          className: 'flex items-center justify-between',
                          children: [
                            jsx('span', {
                              children:
                                item.event === 'frame'
                                  ? `${item.mode} frame${item.did_slide ? ' (SLIDE)' : ''}`
                                  : item.event === 'slide_fetch'
                                    ? `slide_fetch ${item.tool_name || 'row'} @${item.offset ?? 0}`
                                    : `${item.mode} ${item.decision || 'usage'}`,
                            }),
                            jsx('span', {
                              className: 'text-(--ui-text-tertiary)',
                              children:
                                item.event === 'frame'
                                  ? `${item.frame_msg_count}/${item.full_msg_count} msgs`
                                  : item.event === 'slide_fetch'
                                    ? `${formatNum(item.returned_chars)}/${formatNum(item.total_chars)} ch${item.truncated ? '…' : ''}`
                                    : `${formatNum(item.prompt_tokens)} tok`,
                            }),
                          ],
                        }),
                        item.truncation_reason
                          ? jsx('div', {
                              className: 'text-red-400',
                              children: `truncation: ${item.truncation_reason}`,
                            })
                          : null,
                      ],
                    },
                    `${item.ts || idx}-${idx}`,
                  ),
                ),
              }),
        ],
      }),
    ],
  })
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
    const qs = new URLSearchParams({ profile, session_id: sessionId })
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

  const mode = row.effective_mode || (status.config && status.config.mode) || 'dry_run'
  const tokens = row.last_prompt_tokens || readUsageNumbers(usage).prompt || 0
  const pct = percent(tokens, row.context_length)
  const slides = mode === 'dry_run' ? row.shadow_slide_count || 0 : row.slide_count || 0
  const parts = [`${pct}%`]
  if (slides > 0) parts.push(`${slides} ${slides === 1 ? 'slide' : 'slides'}`)
  if (mode === 'dry_run') parts.push('dry run')
  const label = parts.join(' · ')
  const line = row.threshold_tokens > 0 ? ` It slides past ${formatNum(row.threshold_tokens)}.` : ''
  const tip = `${PLUGIN_NAME}: this chat's last request was ${formatNum(tokens)} of ${formatNum(row.context_length)} tokens (${pct}%).${line} Click to ${windowShown ? 'hide' : 'show'} the ${WINDOW_TITLE}.`

  const Icon = sdk.Codicon
  const Button = sdk.Button
  const Tip = sdk.Tip
  const content = [
    Icon ? jsx(Icon, { name: ICON, size: '0.75rem' }, 'icon') : null,
    jsx('span', { children: label }, 'label'),
  ]
  const onClick = () => {
    haptic('tap')
    slideWindow.toggle()
  }
  const className = 'gap-1 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-(--ui-text-primary)'
  const button = Button
    ? jsx(Button, { type: 'button', variant: 'ghost', size: 'xs', 'aria-label': tip, 'aria-pressed': windowShown, className, onClick, children: content })
    : jsx('button', { type: 'button', title: tip, 'aria-pressed': windowShown, className: `inline-flex items-center ${className}`, onClick, children: content })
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
          jsxs('span', { children: [jsx('span', { children: label }), jsx('span', { className: 'block text-(--ui-text-tertiary)', children: description })] }),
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
          run: () => void armSlide(ctx, focusedTarget()),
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

    if (settings.get('openAtStart')) {
      setTimeout(() => {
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
