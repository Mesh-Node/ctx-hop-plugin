# Changelog

All notable changes to Local Attention Layer. Versions through 0.2.0 were named ctx-hop.

## 0.4.1 — 2026-12-17

### One profile per request

- The dashboard routes (`status`, `frames`, `mode`, `slide`, `reset`) use only the profile Hermes bound to the request. A request that names another profile, in its query or its body, gets 403. Earlier versions opened any sibling profile named in the request, so a request bound to one profile could read another profile's frame log or change its state, even where the plugin was disabled.
- `/slide` uses only the profile Hermes bound to the command. Earlier versions searched every profile for the session and wrote there.
- `/slide status` no longer creates a row. For a chat this profile has not recorded, it says so.
- Every `/slide` reply names the profile it acted in.
- The Desktop half no longer names a profile in its requests: `ctx.rest` already reaches the backend of the profile the plugin is scoped to. The Slide Window labels the chat with the profile the backend reports.
- Tests: a two-profile route test, a two-profile `/slide` test, and a Desktop check that no request names a profile.

## 0.4.0 — 2026-12-16

### The protocol is called slide

- `/hop` is now `/slide` (`status`, `now`, `active`, `dry-run`, `reset`); `/hop slide` is `/slide now`.
- The tool `hop_fetch` is now `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`.
- Nothing is registered under the old names. Chats, settings and data from earlier versions keep working: a header stored by 0.3.x is read in the new wording, and old log lines are listed by their new names.

### Desktop

- The Slide Window opens as a tab in the side panel, beside Overview, Files and Terminal, and hides when the side panel collapses. Closing its tab closes only the tab; earlier versions turned the whole plugin off.
- A slide meter under the composer shows the chat's fill and its slides. Click it to show or hide the Slide Window.
- A settings page under Settings → Plugins, three command palette commands, and a shortcut (⌘⌥L) that you can rebind.
- The Slide Window is built from the app's own components and theme colours. The earlier window used styles the app does not ship, so its borders, hovers and warning colours never showed.
- It refreshes only while it is on screen, with timers the app tracks.

### Engine and log

- The truncation check no longer flags a gateway restart or a new turn: the first reading after the engine starts is a baseline, and the first request of a new turn is compared with the previous turn's first request. A real cut still flags. A notice records its time and clears after three clean requests.
- Every slide names what armed it (`threshold`, `command`, `window`, `palette`, `compress`), and every armed slide writes one `slide_armed` line.
- Every `frames.jsonl` line carries `ts` and the plugin `version`.
- `/slide status` and `/slide active` name the configured slide line instead of a fixed 80%.
- An attached image counts as a fixed stand-in (1,600 tokens), not as the characters of its data URL, so a vision result is not reported as a truncated prompt.
- The catalog banner is the sample artwork, fitted to 1200×600.

## 0.3.2 — 2026-12-16

- The Hop Window opens on demand. Closing it no longer turns the plugin's Desktop half off.

## 0.3.1 — 2026-12-15

- `hop_fetch` is registered through `ctx.register_tool`, so the tool the manifest declares matches what the plugin registers.
- When PyYAML is missing, settings are read with `ruamel.yaml`, which Hermes pins, instead of a private Hermes module.
- `install.sh` changes `config.yaml` only through the `hermes` commands that own each key.

## 0.3.0 — 2026-12-14

- Renamed from ctx-hop to Local Attention Layer (`local-attention-layer`). An install that began as ctx-hop keeps its settings and the cursor of every chat it already cut.
- Settings are read from where Hermes keeps plugin settings (`plugins.entries.local-attention-layer.settings`), setting by setting.

## 0.2.0 — 2026-12-11

- The first version in this repository, named ctx-hop: a stepped sliding attention window with a context engine, the `/hop` command, dashboard routes and a Desktop pane. Nothing is summarized; the transcript stays on disk.
- Slides are not reported as compressions.
