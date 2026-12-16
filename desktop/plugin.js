// Local Attention Layer, Desktop half — plain ESM, zero build step.
// Auto-reconciled from <hermes_home>/plugins/local-attention-layer/desktop/plugin.js.
//
// The engine runs in the gateway. This half only shows it: a status-bar chip that is always there,
// and a Slide Window opened on demand from that chip or the command palette. The Slide Window is an
// on-demand workspace tile (host.openWorkspace) with its own close handler, so closing it closes
// the tile and nothing else. A docked pane would not work here: Hermes turns a single-pane plugin
// off when that pane is closed, which also removed the chip and read as the protocol stopping.

import * as sdk from '@hermes/plugin-sdk'
import {
  PALETTE_AREA,
  PANES_AREA,
  STATUSBAR_AREAS,
  haptic,
  host,
  useValue,
} from '@hermes/plugin-sdk'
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
const WINDOW_TITLE = 'Slide Window'
// host.openWorkspace id; the host names the tile's pane `plugin-workspace:<id>`.
const WINDOW_KEY = PLUGIN_ID
const WINDOW_PANE_ID = `plugin-workspace:${WINDOW_KEY}`
// Docked pane for desktops that predate host.openWorkspace; contributed pane ids are `<plugin>:<pane>`.
const PANE_ID = 'attention'
const LEGACY_PANE_ID = `${PLUGIN_ID}:${PANE_ID}`
const POLL_MS = 4000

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

  const toggleMode = async () => {
    if (!sessionId || busyAction) return
    const nextMode = mode === 'dry_run' ? 'active' : 'dry_run'
    setBusyAction(true)
    try {
      await ctx.rest('/mode', {
        method: 'POST',
        body: { profile, session_id: sessionId, mode: nextMode },
      })
      haptic('tap')
      host.notify({ kind: 'info', message: `Local Attention Layer: ${sessionId.slice(0, 12)} → ${nextMode}` })
      await refresh()
    } catch (err) {
      host.notifyError(err, 'Failed to switch Local Attention Layer mode')
    } finally {
      setBusyAction(false)
    }
  }

  const triggerSlide = async () => {
    if (!sessionId || busyAction) return
    setBusyAction(true)
    try {
      await ctx.rest('/slide', {
        method: 'POST',
        body: { profile, session_id: sessionId },
      })
      haptic('tap')
      host.notify({ kind: 'info', message: `Local Attention Layer: armed ${mode === 'dry_run' ? 'shadow ' : ''}slide for next call` })
      await refresh()
    } catch (err) {
      host.notifyError(err, 'Failed to arm a Local Attention Layer slide')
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
              jsx('span', { className: 'font-semibold text-sm', children: 'Slide Window' }),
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
            onClick: () => void toggleMode(),
            className: 'rounded border border-current/20 px-2.5 py-1 hover:bg-current/10 disabled:opacity-40',
            children: mode === 'dry_run' ? 'Switch to Active' : 'Switch to Dry Run',
          }),
          jsx('button', {
            type: 'button',
            disabled: !sessionId || busyAction || Boolean(backendError),
            onClick: () => void triggerSlide(),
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

function SlideStatusChip({ ctx, onOpen }) {
  const runtimeSid = useValue(host.state.focusedSessionId)
  const storedSid = useValue(host.state.focusedStoredSessionId)
  const profile = useFocusedProfile()
  const usage = useValue(host.state.focusedUsage)
  const sessionId = pickSessionId(storedSid, runtimeSid)
  const [label, setLabel] = useState('Slide --')

  useEffect(() => {
    const live = readUsageNumbers(usage)
    if (live.contextLength > 0) {
      const pct = Math.round((live.prompt / live.contextLength) * 100)
      setLabel(`Slide ${pct}%`)
    }
    if (!sessionId) return
    let active = true
    const qs = new URLSearchParams({ profile, session_id: sessionId })
    ctx
      .rest(`/status?${qs.toString()}`)
      .then(res => {
        if (!active || !res) return
        const row = res.session
        const mode = row?.effective_mode || res.config?.mode || 'dry_run'
        const tag = mode === 'dry_run' ? 'DRY' : 'ACT'
        if (row && row.context_length > 0) {
          const pct = Math.round((row.peak_prompt_tokens / row.context_length) * 100)
          const slides = mode === 'dry_run' ? row.shadow_slide_count : row.slide_count
          setLabel(slides > 0 ? `Slide ${pct}% · #${slides} (${tag})` : `Slide ${pct}% (${tag})`)
        } else {
          setLabel(`Slide (${tag})`)
        }
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [ctx, profile, sessionId, usage])

  return jsx('button', {
    type: 'button',
    title: `Local Attention Layer: open the ${WINDOW_TITLE}`,
    className: 'px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:text-(--ui-text-primary)',
    onClick: () => {
      haptic('tap')
      onOpen()
    },
    children: label,
  })
}

// One Slide Window per plugin load. A second open re-fronts the tile instead of stacking another one.
function createSlideWindow(ctx) {
  let closeTile = null
  const usesWorkspace = typeof host.openWorkspace === 'function'

  const reveal = paneId => {
    if (typeof host.revealPane === 'function') host.revealPane(paneId)
  }

  const open = () => {
    if (!usesWorkspace) {
      reveal(LEGACY_PANE_ID)
      return
    }
    if (closeTile) {
      reveal(WINDOW_PANE_ID)
      return
    }
    const Icon = sdk.Codicon
    try {
      closeTile = host.openWorkspace(WINDOW_KEY, {
        title: WINDOW_TITLE,
        surface: 'tool-panel',
        minWidth: '20rem',
        tabLead: Icon ? () => createElement(Icon, { name: 'pulse', size: '0.8rem' }) : undefined,
        onClose: () => {
          closeTile = null
        },
        render: () => jsx(SlidePane, { ctx }),
      })
    } catch (err) {
      closeTile = null
      host.notifyError(err, `Could not open the ${WINDOW_TITLE}`)
    }
  }

  const dispose = () => {
    const close = closeTile
    closeTile = null
    if (typeof close === 'function') close()
  }

  return { open, dispose, usesWorkspace }
}

export default {
  id: PLUGIN_ID,
  name: 'Local Attention Layer',
  defaultEnabled: true,
  register(ctx) {
    const slideWindow = createSlideWindow(ctx)
    const contributions = [
      {
        id: 'status-chip',
        area: STATUSBAR_AREAS.right,
        order: 125,
        render: () => jsx(SlideStatusChip, { ctx, onOpen: slideWindow.open }),
      },
      {
        id: 'palette-open',
        area: PALETTE_AREA,
        data: {
          id: `${PLUGIN_ID}.open`,
          label: `Local Attention Layer: Open ${WINDOW_TITLE}`,
          keywords: ['slide', 'attention', 'context', 'window', 'frame'],
          run: slideWindow.open,
        },
      },
    ]
    if (!slideWindow.usesWorkspace) {
      contributions.unshift({
        id: PANE_ID,
        area: PANES_AREA,
        title: WINDOW_TITLE,
        data: { placement: 'right', width: '320px', collapsible: true },
        render: () => jsx(SlidePane, { ctx }),
      })
    }
    ctx.registerMany(contributions)
    if (typeof ctx.onDispose === 'function') ctx.onDispose(slideWindow.dispose)
  },
}
