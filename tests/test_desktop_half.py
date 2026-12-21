"""The Desktop half, run in Node against a stand-in for '@hermes/plugin-sdk' and 'react'.

What the person sees, and what must hold:

* No docked pane and no status-bar chip. Hermes turns a single-pane plugin off when that pane is
  closed, and the redesigned shell has no status bar.
* The Slide Window opens on demand as a tab in the side panel (host.openWorkspace, tool-panel
  surface). Toggling it fronts a hidden tab, closes a visible one, and opens it again after its tab
  was closed. Closing the tab leaves every other part of the plugin in place.
* A slide meter under the composer, a palette command per action, a rebindable shortcut, and a
  settings page whose switches turn the meter off and on and open the window at startup.
* The Slide Window reads as the app does: an empty state for no chat and for a chat the engine has
  not framed, the chat's fill against the slide line, a mode switch that posts the chosen mode, the
  frame's numbers and readable recent activity. Colours come only from theme variables, and every
  utility class it uses is one the app's own source uses (the app's stylesheet holds no others).
* Every component calls the same hooks on every render: React fails a component whose hook count
  changes between renders.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JS = REPO_ROOT / "desktop" / "plugin.js"
NODE = shutil.which("node")

SDK_STUB = r"""
export const PALETTE_AREA = 'palette'
export const KEYBINDS_AREA = 'keybinds'
export const COMPOSER_AREAS = { top: 'composer.top', underside: 'composer.underside' }
export const haptic = () => {}
export function Codicon() { return null }
export function Button() { return null }
export function Tip() { return null }
export function ToggleRow() { return null }
export function PanelSectionLabel() { return null }
export function PanelMeta() { return null }
export function PanelEmpty() { return null }
export function EmptyState() { return null }
export function ErrorState() { return null }
export function SegmentedControl() { return null }
export function Badge() { return null }
export const relativeTime = () => '1 min ago'
const atom = value => ({ value, get() { return this.value } })
// The Slide Window's on-screen state, as host.paneVisibility reports it.
export const visibility = atom(false)
export const calls = { useValue: 0, opened: [], revealed: [], closed: 0, errors: [], notices: [], visibilityIds: [], nextStates: [], runEffects: false, cleanups: [] }
export const host = {
  state: {
    focusedSessionId: atom('local-test'),
    focusedStoredSessionId: atom(''),
    focusedSessionProfile: atom('default'),
    profile: atom('default'),
    focusedUsage: atom({ prompt_tokens: 1000, context_length: 10000 }),
    gateway: atom('ready'),
  },
  notify: n => calls.notices.push(n),
  notifyError: (err, message) => calls.errors.push(message),
  revealPane: id => calls.revealed.push(id),
  paneVisibility: id => { calls.visibilityIds.push(id); return visibility },
  openWorkspace: (id, options) => {
    let open = true
    const close = () => {
      if (!open) return
      open = false
      calls.closed += 1
      visibility.value = false
      options.onClose?.()
    }
    calls.opened.push({ id, options, close })
    return close
  },
}
export function useValue(store) {
  calls.useValue += 1
  return store ? store.value : undefined
}
"""

REACT_STUB = r"""
import { calls } from '@hermes/plugin-sdk'
export function createElement(type, props, ...children) {
  return { type, props: { ...(props || {}), children: children.length <= 1 ? children[0] : children } }
}
// A test can queue the next useState values to render a component in a given state.
export function useState(initial) {
  const value = calls.nextStates.length ? calls.nextStates.shift() : (typeof initial === 'function' ? initial() : initial)
  return [value, () => {}]
}
// Effects run only when a test asks, so a render does not start timers it never stops.
export function useEffect(fn) { if (calls.runEffects) calls.cleanups.push(fn()) }
export function useCallback(fn) { return fn }
export default { createElement, useState, useEffect, useCallback }
"""

RUNNER = r"""
import assert from 'node:assert/strict'
import { Badge, PanelEmpty, SegmentedControl, calls, host, visibility } from '@hermes/plugin-sdk'

const plugin = (await import('./plugin.js')).default
const PANE = 'plugin-workspace:local-attention-layer'

// A profile that has already had its first load, unless the test says otherwise: `firstLoad: true`
// leaves the storage as a fresh install has it, with nothing saved.
function makeCtx(stored = {}, { firstLoad = false } = {}) {
  const ctx = {
    registered: [],
    settingsPages: [],
    disposers: [],
    store: new Map(Object.entries(firstLoad ? stored : { openedOnce: true, ...stored })),
    storage: {
      get: (key, fallback) => (ctx.store.has(key) ? ctx.store.get(key) : fallback),
      set: (key, value) => ctx.store.set(key, value),
      remove: key => ctx.store.delete(key),
    },
    register(c) {
      this.registered.push(c)
      let live = true
      return () => {
        if (!live) return
        live = false
        this.registered.splice(this.registered.indexOf(c), 1)
      }
    },
    registerMany(items) {
      const disposers = items.map(c => this.register(c))
      return () => disposers.forEach(fn => fn())
    },
    registerSettingsPage(page) { this.settingsPages.push(page); return () => {} },
    onDispose(fn) { this.disposers.push(fn) },
    onEvent() { return () => {} },
    restCalls: [],
    rest: async (path, options) => { ctx.restCalls.push({ path, body: options && options.body }); return {} },
    setTimeout: (fn, ms) => { const id = setTimeout(fn, ms); return () => clearTimeout(id) },
    setInterval: (fn, ms) => { const id = setInterval(fn, ms); return () => clearInterval(id) },
  }
  return ctx
}
const inArea = (ctx, area) => ctx.registered.filter(c => c.area === area)
const render = element => element.type(element.props)
const hooksUsedBy = fn => { const before = calls.useValue; fn(); return calls.useValue - before }
const tick = () => new Promise(resolve => setTimeout(resolve, 0))
const findAll = (node, pred, out = []) => {
  if (!node || typeof node !== 'object') return out
  if (pred(node)) out.push(node)
  for (const kid of [].concat(node.props?.children ?? [])) findAll(kid, pred, out)
  return out
}

// ---- what registers --------------------------------------------------------------------------
const ctx = makeCtx()
plugin.register(ctx)
assert.equal(inArea(ctx, 'panes').length, 0, 'no docked pane: closing it would turn the plugin off')
assert.equal(ctx.registered.filter(c => String(c.area).startsWith('statusBar')).length, 0, 'no status-bar chip')
assert.equal(inArea(ctx, 'composer.underside').length, 1, 'the slide meter is on by default')
const palette = Object.fromEntries(inArea(ctx, 'palette').map(c => [c.data.id, c.data]))
assert.deepEqual(Object.keys(palette).sort(), [
  'local-attention-layer.slide-now', 'local-attention-layer.switch-mode', 'local-attention-layer.toggle-window'])
const keybinds = inArea(ctx, 'keybinds')
assert.equal(keybinds.length, 1)
assert.deepEqual(keybinds[0].data.defaults, ['mod+alt+l'])
assert.equal(keybinds[0].data.id, 'local-attention-layer.toggle-window')
assert.equal(ctx.settingsPages.length, 1)
assert.equal(ctx.settingsPages[0].title, 'Local Attention Layer')
assert.equal(calls.opened.length, 0, 'the Slide Window does not open by itself')

// ---- the Slide Window toggle -----------------------------------------------------------------
const toggle = palette['local-attention-layer.toggle-window'].run
toggle()
assert.equal(calls.opened.length, 1, 'closed -> opens')
const first = calls.opened[0]
assert.equal(first.id, 'local-attention-layer')
assert.equal(first.options.title, 'Slide Window')
assert.equal(first.options.surface, 'tool-panel', 'a tab in the side panel, not a column of its own')
assert.equal(typeof first.options.tabLead, 'function')
assert.equal(typeof first.options.render, 'function')
assert.equal(typeof first.options.onClose, 'function')

visibility.value = false  // open, but the side panel is collapsed or another tab is in front
toggle()
assert.equal(calls.opened.length, 1, 'a hidden window is fronted, not opened twice')
assert.deepEqual(calls.revealed, [PANE])

visibility.value = true   // open and on screen
toggle()
assert.equal(calls.closed, 1, 'a visible window closes')
toggle()
assert.equal(calls.opened.length, 2, 'and opens again')

visibility.value = true
calls.opened[1].close()   // the person closes the tab
assert.equal(calls.closed, 2)
assert.equal(inArea(ctx, 'composer.underside').length, 1, 'closing the tab leaves the meter')
assert.equal(inArea(ctx, 'palette').length, 3, 'and the commands')
keybinds[0].data.run()
assert.equal(calls.opened.length, 3, 'the shortcut opens it again')

// ---- the meter -------------------------------------------------------------------------------
const meterElement = inArea(ctx, 'composer.underside')[0].render()
calls.nextStates.push(null)
assert.equal(render(meterElement), null, 'no meter for a chat the engine has not seen')
const status = { session: { effective_mode: 'active', context_length: 1_000_000, last_prompt_tokens: 393_706,
  peak_prompt_tokens: 393_706, threshold_tokens: 800_000, slide_count: 2, shadow_slide_count: 0 }, config: { mode: 'active' } }
calls.nextStates.push(status)
const meter = render(meterElement)
assert.ok(meter, 'the meter shows for a chat the engine has seen')
const meterText = JSON.stringify(meter)
assert.ok(meterText.includes('39%'), meterText)
assert.ok(meterText.includes('2 slides'), meterText)
const findClick = node => {
  if (!node || typeof node !== 'object') return null
  if (node.props && typeof node.props.onClick === 'function') return node.props.onClick
  const kids = node.props ? [].concat(node.props.children ?? []) : []
  for (const kid of kids) { const hit = findClick(kid); if (hit) return hit }
  return null
}
visibility.value = true
findClick(meter)()
assert.equal(calls.closed, 3, 'clicking the meter toggles the window')

const meterHooks = () => { calls.nextStates.push(status); render(meterElement) }
host.state.focusedSessionProfile.value = 'work'
const withProfile = hooksUsedBy(meterHooks)
host.state.focusedSessionProfile.value = ''
const withoutProfile = hooksUsedBy(meterHooks)
assert.equal(withProfile, withoutProfile, 'meter hook count does not depend on the focused profile')

// ---- the Slide Window content ----------------------------------------------------------------
toggle()
const paneElement = calls.opened.at(-1).options.render()
host.state.focusedSessionProfile.value = 'work'
const paneWith = hooksUsedBy(() => render(paneElement))
host.state.focusedSessionProfile.value = null
const paneWithout = hooksUsedBy(() => render(paneElement))
assert.equal(paneWith, paneWithout, 'Slide Window hook count does not depend on the focused profile')
host.state.focusedSessionProfile.value = 'default'

// ---- the Slide Window's states ---------------------------------------------------------------
// SlidePane's useState order: status, frames, backend error, busy.
host.state.focusedSessionId.value = ''
const noChatHooks = hooksUsedBy(() => render(paneElement))
let tree = render(paneElement)
assert.ok(findAll(tree, n => n.type === PanelEmpty).some(n => n.props.title === 'No chat in focus'), 'empty state with no chat')
host.state.focusedSessionId.value = 'local-test'
assert.equal(noChatHooks, hooksUsedBy(() => render(paneElement)), 'same hooks with and without a chat')

calls.nextStates.push(null, [], null, false)
tree = render(paneElement)
assert.ok(findAll(tree, n => n.type === PanelEmpty).some(n => n.props.title === 'Not framed yet'), 'empty state for a chat the engine has not seen')

const frames = [
  { event: 'usage', ts: 100, prompt_tokens: 403_202, decision: 'under' },
  { event: 'frame', ts: 99, did_slide: false, frame_msg_count: 294, full_msg_count: 825, dropped_msg_count: 532, stubbed_tool_count: 10 },
  { event: 'slide_fetch', ts: 98, tool_name: 'read_file', returned_chars: 12_000, total_chars: 29_000, success: true },
  { event: 'frame', ts: 97, did_slide: true, slide_count: 2, dropped_msg_count: 532, frame_msg_count: 46, full_msg_count: 577 },
  { event: 'slide_armed', ts: 96, source: 'window', shadow: false },
  { event: 'usage', ts: 95, prompt_tokens: 393_706, decision: 'under', truncation_reason: 'tokens_fell_while_request_grew' },
]
const activeRow = { ...status.session, cursor_uid: 'abcdef0123456789abcdef0123456789', last_slide_at: 90, pending_slide: false, error_count: 0 }
calls.nextStates.push({ session: activeRow, config: { mode: 'active' } }, frames, null, false)
tree = render(paneElement)
const paneText = JSON.stringify(tree)
for (const want of ['39%', '393,706 of 1,000,000 tokens', 'passes 800,000', '294 of 825 messages', '532 before the cursor',
                    '10 tool results', 'Slide #2', 'Fetched read_file', 'Request · 403,202 tokens',
                    'Slide armed · from the Slide Window', 'Possible truncation · billed tokens fell while the request grew']) {
  assert.ok(paneText.includes(want), `the window shows "${want}"`)
}
const modeSwitch = findAll(tree, n => n.type === SegmentedControl)
assert.equal(modeSwitch.length, 1, 'one mode switch')
assert.equal(modeSwitch[0].props.value, 'active')
modeSwitch[0].props.onChange('dry_run')
await tick()
assert.ok(ctx.restCalls.some(c => c.path === '/mode' && c.body && c.body.mode === 'dry_run'), 'the switch posts the chosen mode')
const slideButton = findAll(tree, n => typeof n.type === 'function' && n.type.name === 'Button' && JSON.stringify(n.props.children).includes('Slide on next call'))
assert.equal(slideButton.length, 1, 'one Slide on next call button')
slideButton[0].props.onClick()
await tick()
assert.ok(ctx.restCalls.some(c => c.path === '/slide' && c.body && c.body.source === 'window'), 'the window names itself')
palette['local-attention-layer.slide-now'].run()
await tick()
assert.ok(ctx.restCalls.some(c => c.path === '/slide' && c.body && c.body.source === 'palette'), 'the palette names itself')
assert.ok(ctx.restCalls.length > 0, 'the window and the palette called the backend')
for (const c of ctx.restCalls) {
  assert.ok(!String(c.path).includes('profile='), `no request names a profile in its query: ${c.path}`)
  assert.ok(!(c.body && Object.prototype.hasOwnProperty.call(c.body, 'profile')), `no request names a profile in its body: ${c.path}`)
}

calls.nextStates.push({ session: { ...activeRow, last_truncation_reason: 'tokens_fell_while_request_grew', last_truncation_at: 95 }, config: { mode: 'active' } }, frames, null, false)
const flaggedText = JSON.stringify(render(paneElement))
assert.ok(flaggedText.includes('Possible provider truncation 1 min ago') && flaggedText.includes('clears after three clean requests'), 'the notice says when, and when it clears')

calls.nextStates.push({ session: { ...activeRow, pending_slide: true }, config: { mode: 'active' } }, frames, null, false)
tree = render(paneElement)
assert.ok(findAll(tree, n => n.type === Badge).some(n => String(n.props.children).includes('Armed')), 'an armed slide shows as a badge')

const dryRow = { ...activeRow, effective_mode: 'dry_run', shadow_cursor_uid: 'f'.repeat(32), shadow_slide_count: 1 }
calls.nextStates.push({ session: dryRow, config: { mode: 'dry_run' } }, frames, null, false)
tree = render(paneElement)
assert.ok(JSON.stringify(tree).includes('Would send'), 'dry run says what it would send')
assert.equal(findAll(tree, n => n.type === SegmentedControl)[0].props.value, 'dry_run')

// ---- the window polls only while it is on screen ---------------------------------------------
calls.runEffects = true
const restBefore = ctx.restCalls.length
visibility.value = false
calls.nextStates.push({ session: activeRow, config: { mode: 'active' } }, frames, null, false)
render(paneElement)
await tick()
assert.equal(ctx.restCalls.length, restBefore, 'a hidden window does not poll')
visibility.value = true
calls.nextStates.push({ session: activeRow, config: { mode: 'active' } }, frames, null, false)
render(paneElement)
await tick()
assert.ok(ctx.restCalls.length > restBefore, 'a window on screen refreshes')
calls.runEffects = false
calls.cleanups.splice(0).forEach(stop => { if (typeof stop === 'function') stop() })

// ---- settings --------------------------------------------------------------------------------
const settingsTree = render(ctx.settingsPages[0].render())
const rows = []
const collect = node => {
  if (!node || typeof node !== 'object') return
  if (node.props && typeof node.props.onChange === 'function' && typeof node.props.label === 'string') rows.push(node.props)
  for (const kid of [].concat(node.props?.children ?? [])) collect(kid)
}
collect(settingsTree)
const row = label => rows.find(r => r.label === label)
assert.ok(row('Slide meter under the composer'), JSON.stringify(rows.map(r => r.label)))
assert.ok(row('Open the Slide Window when Hermes starts'))
assert.equal(row('Slide meter under the composer').checked, true)
row('Slide meter under the composer').onChange(false)
assert.equal(inArea(ctx, 'composer.underside').length, 0, 'switching the meter off removes it')
assert.equal(ctx.store.get('meter'), false, 'and remembers it')
row('Slide meter under the composer').onChange(true)
assert.equal(inArea(ctx, 'composer.underside').length, 1, 'switching it on brings it back')

const quiet = makeCtx({ meter: false })
plugin.register(quiet)
assert.equal(inArea(quiet, 'composer.underside').length, 0, 'a stored "off" is honoured at load')

const opensBefore = calls.opened.length
const eager = makeCtx({ openAtStart: true })
plugin.register(eager)
await tick()
assert.equal(calls.opened.length, opensBefore + 1, 'open at startup opens the window once')

// ---- the first load after the plugin is turned on ---------------------------------------------
const settled = makeCtx()
const beforeSettled = calls.opened.length
plugin.register(settled)
await tick()
assert.equal(calls.opened.length, beforeSettled, 'a later launch leaves the side panel alone')
settled.disposers.forEach(fn => fn())

const fresh = makeCtx({}, { firstLoad: true })
const beforeFresh = calls.opened.length
plugin.register(fresh)
await tick()
assert.equal(calls.opened.length, beforeFresh + 1, 'the first load opens the Slide Window')
assert.equal(calls.opened.at(-1).options.surface, 'tool-panel', 'in the side panel')
assert.equal(fresh.store.get('openedOnce'), true, 'and remembers that it did')
assert.equal(fresh.store.has('openAtStart'), false, 'without switching on "open when Hermes starts"')
fresh.disposers.forEach(fn => fn())

const again = makeCtx(Object.fromEntries(fresh.store), { firstLoad: true })
const beforeAgain = calls.opened.length
plugin.register(again)
await tick()
assert.equal(calls.opened.length, beforeAgain, 'the next launch does not open it again')
again.disposers.forEach(fn => fn())

// Nowhere to remember the first load: opening it on every launch would be worse than never.
const forgetful = makeCtx({}, { firstLoad: true })
delete forgetful.storage
const beforeForgetful = calls.opened.length
plugin.register(forgetful)
await tick()
assert.equal(calls.opened.length, beforeForgetful, 'a Desktop without plugin storage never opens it unasked')
forgetful.disposers.forEach(fn => fn())

// ---- unload ----------------------------------------------------------------------------------
const closedBefore = calls.closed
ctx.disposers.forEach(fn => fn())
assert.equal(calls.closed, closedBefore + 1, 'unloading the plugin closes its open tab')
assert.deepEqual(calls.errors, [])

// ---- a desktop without host.openWorkspace ----------------------------------------------------
const openWorkspace = host.openWorkspace
delete host.openWorkspace
const old = makeCtx()
plugin.register(old)
assert.equal(inArea(old, 'panes').length, 0, 'never a docked pane')
inArea(old, 'palette').find(c => c.data.id.endsWith('.toggle-window')).data.run()
assert.ok(calls.notices.some(n => n.kind === 'warning'), 'it asks for a newer Desktop instead')
const noticesBefore = calls.notices.length
const oldAndNew = makeCtx({}, { firstLoad: true })
plugin.register(oldAndNew)
await tick()
assert.equal(calls.notices.length, noticesBefore, 'a first load there shows no unasked warning')
assert.equal(oldAndNew.store.has('openedOnce'), false, 'and still counts as the first once the Desktop is updated')
host.openWorkspace = openWorkspace

console.log('OK')
"""


def _harness(tmp_path: Path, plugin_js: Path) -> Path:
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    shutil.copyfile(plugin_js, tmp_path / "plugin.js")
    for name, body in (("@hermes/plugin-sdk", SDK_STUB), ("react", REACT_STUB)):
        pkg = tmp_path / "node_modules" / name
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(
            json.dumps({"name": name, "type": "module", "main": "index.js"}), encoding="utf-8")
        (pkg / "index.js").write_text(body, encoding="utf-8")
    (tmp_path / "runner.mjs").write_text(RUNNER, encoding="utf-8")
    return tmp_path


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_slide_window_is_a_side_panel_tab_with_a_meter_a_shortcut_and_settings(tmp_path):
    root = _harness(tmp_path, PLUGIN_JS)
    proc = subprocess.run([NODE, "runner.mjs"], cwd=root, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("OK")


def test_the_desktop_half_imports_only_the_sdk_and_react():
    source = PLUGIN_JS.read_text(encoding="utf-8")
    modules = set(re.findall(r"^\s*import\b[^'\"]*?from\s+['\"]([^'\"]+)['\"]", source, flags=re.M | re.S))
    assert modules == {"@hermes/plugin-sdk", "react"}


def _code_without_comments(source: str) -> str:
    return "\n".join(line for line in source.splitlines() if not line.lstrip().startswith("//"))


PALETTE = ("slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo"
           "|violet|purple|fuchsia|pink|rose")


def test_the_desktop_half_uses_theme_colours_only():
    code = _code_without_comments(PLUGIN_JS.read_text(encoding="utf-8"))
    problems = []
    problems += re.findall(r"#[0-9a-fA-F]{3,8}\b", code)
    problems += re.findall(r"\b(?:rgba?|hsla?)\(", code)
    problems += re.findall(rf"\b(?:bg|text|border|ring|fill|stroke|from|via|to|outline|divide|shadow|decoration)-(?:{PALETTE})-\d{{2,3}}\b", code)
    problems += re.findall(r"['\"](?:black|white)['\"]", code)
    assert not problems, f"use var(--ui-*) theme variables instead of: {sorted(set(problems))}"


def _app_source_tokens() -> set[str] | None:
    root = Path(os.environ.get("HERMES_AGENT_ROOT", Path.home() / ".hermes" / "hermes-agent")) / "apps" / "desktop" / "src"
    if not root.is_dir():
        return None
    tokens: set[str] = set()
    for path in root.rglob("*"):
        if path.suffix in {".ts", ".tsx", ".css"} and "node_modules" not in path.parts:
            try:
                tokens.update(re.split(r"[\s'\"`]+", path.read_text(encoding="utf-8", errors="ignore")))
            except OSError:
                continue
    return tokens


def test_every_utility_class_the_desktop_half_uses_exists_in_the_app():
    """The app's stylesheet is built from the app's own source, so a class only a plugin uses has no CSS."""
    code = _code_without_comments(PLUGIN_JS.read_text(encoding="utf-8"))
    assert not re.search(r"className:\s*`", code), "build class names from fixed strings, never a template"
    used = {token for value in re.findall(r"className:\s*'([^']*)'", code) for token in value.split()}
    assert used, "no className strings found"
    tokens = _app_source_tokens()
    if tokens is None:
        pytest.skip("the Hermes desktop source is not on this machine")
    missing = sorted(token for token in used if token not in tokens)
    assert not missing, f"classes the app's own source never uses (no CSS exists for them): {missing}"
