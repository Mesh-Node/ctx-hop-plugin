"""The Desktop half, run in Node against a stand-in for '@hermes/plugin-sdk' and 'react'.

Hermes turns a single-pane plugin off when that pane is closed. The Slide Window is therefore an
on-demand workspace tile with its own close handler, and closing it must leave the status chip and
the plugin in place. These tests also hold the components to a fixed hook count, because React
fails a component whose hooks change in number between renders.
"""

from __future__ import annotations

import json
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
export const PANES_AREA = 'panes'
export const STATUSBAR_AREAS = { left: 'statusbar.left', right: 'statusbar.right' }
export const haptic = () => {}
export function Codicon() { return null }
const atom = value => ({ value, get() { return this.value } })
export const calls = { useValue: 0, opened: [], revealed: [], closed: 0, errors: [] }
export const host = {
  state: {
    focusedSessionId: atom('local-test'),
    focusedStoredSessionId: atom(''),
    focusedSessionProfile: atom('default'),
    profile: atom('default'),
    focusedUsage: atom({ prompt_tokens: 1000, context_length: 10000 }),
    gateway: atom('ready'),
  },
  notify: () => {},
  notifyError: (err, message) => calls.errors.push(message),
  revealPane: id => calls.revealed.push(id),
  openWorkspace: (id, options) => {
    let open = true
    const close = () => {
      if (!open) return
      open = false
      calls.closed += 1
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
export function createElement(type, props, ...children) {
  return { type, props: { ...(props || {}), children: children.length <= 1 ? children[0] : children } }
}
export function useState(initial) { return [typeof initial === 'function' ? initial() : initial, () => {}] }
export function useEffect() {}
export function useCallback(fn) { return fn }
export default { createElement, useState, useEffect, useCallback }
"""

RUNNER = r"""
import assert from 'node:assert/strict'
import { calls, host } from '@hermes/plugin-sdk'

const plugin = (await import('./plugin.js')).default

function makeCtx() {
  return {
    registered: [],
    disposers: [],
    registerMany(items) { this.registered.push(...items) },
    onDispose(fn) { this.disposers.push(fn) },
    onEvent() { return () => {} },
    rest: async () => ({}),
  }
}
const hooksUsedBy = render => { const before = calls.useValue; render(); return calls.useValue - before }

// A desktop with host.openWorkspace: no docked pane, so Close can never turn the plugin off.
const ctx = makeCtx()
plugin.register(ctx)
assert.equal(ctx.registered.filter(c => c.area === 'panes').length, 0, 'no docked pane')
const chip = ctx.registered.find(c => c.area === 'statusbar.right')
const palette = ctx.registered.find(c => c.area === 'palette')
assert.ok(chip, 'status chip registered')
assert.equal(palette?.data?.id, 'local-attention-layer.open')

palette.data.run()
assert.equal(calls.opened.length, 1, 'palette opens the Slide Window')
const first = calls.opened[0]
assert.equal(first.id, 'local-attention-layer')
assert.equal(first.options.title, 'Slide Window')
assert.equal(first.options.surface, 'tool-panel')
assert.equal(typeof first.options.render, 'function')
assert.equal(typeof first.options.onClose, 'function')

palette.data.run()
assert.equal(calls.opened.length, 1, 'a second open re-fronts the tile')
assert.deepEqual(calls.revealed, ['plugin-workspace:local-attention-layer'])

first.close()  // the person closes the tile; the host runs its closer
assert.equal(calls.closed, 1)
const chipElement = chip.render()
chipElement.type(chipElement.props).props.onClick()
assert.equal(calls.opened.length, 2, 'the chip reopens the Slide Window after a close')
assert.ok(ctx.registered.includes(chip), 'the chip survives the close')

host.state.focusedSessionProfile.value = 'default'
const chipWithProfile = hooksUsedBy(() => chipElement.type(chipElement.props))
host.state.focusedSessionProfile.value = ''
const chipWithout = hooksUsedBy(() => chipElement.type(chipElement.props))
assert.equal(chipWithProfile, chipWithout, 'chip hook count does not depend on the focused profile')

const paneElement = calls.opened[1].options.render()
host.state.focusedSessionProfile.value = 'work'
const paneWithProfile = hooksUsedBy(() => paneElement.type(paneElement.props))
host.state.focusedSessionProfile.value = null
const paneWithout = hooksUsedBy(() => paneElement.type(paneElement.props))
assert.equal(paneWithProfile, paneWithout, 'Slide Window hook count does not depend on the focused profile')

ctx.disposers.forEach(fn => fn())  // plugin unload closes the open tile
assert.equal(calls.closed, 2, 'unloading the plugin closes its tile')
assert.deepEqual(calls.errors, [])

// A desktop without host.openWorkspace keeps the docked pane.
const openWorkspace = host.openWorkspace
delete host.openWorkspace
const legacy = makeCtx()
plugin.register(legacy)
assert.ok(legacy.registered.some(c => c.area === 'panes' && c.id === 'attention'), 'docked pane fallback')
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
def test_the_slide_window_opens_on_demand_and_closing_it_keeps_the_plugin(tmp_path):
    root = _harness(tmp_path, PLUGIN_JS)
    proc = subprocess.run([NODE, "runner.mjs"], cwd=root, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip().endswith("OK")


def test_the_desktop_half_imports_only_the_sdk_and_react():
    source = PLUGIN_JS.read_text(encoding="utf-8")
    modules = set(re.findall(r"^\s*import\b[^'\"]*?from\s+['\"]([^'\"]+)['\"]", source, flags=re.M | re.S))
    assert modules == {"@hermes/plugin-sdk", "react"}
