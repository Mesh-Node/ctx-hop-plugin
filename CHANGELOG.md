# Changelog

Release notes for Local Attention Layer, newest first, in the shape Hermes Agent uses for its release notes. Each version is a tag in this repository and a GitHub release. Versions through 0.2.0 were named ctx-hop.

## Local Attention Layer 0.4.3

**Release Date:** December 21, 2026

### Turned on means on

Through 0.4.2 a profile with no saved `mode` ran in dry run, so turning the plugin on and selecting it as the context engine still changed nothing until a third setting was written. A profile with no saved `mode` now runs **active**. The Desktop app also opens the Slide Window in the side panel the first time it loads the plugin, once, so the switch shows where the engine lives.

Only two defaults moved. The plugin writes nothing to `config.yaml`, and Hermes is unchanged.

**This changes a profile that relied on the old default.** If this plugin is your context engine and you never saved a `mode`, updating takes that profile from dry run to active: chats past the slide line start receiving the frame. The transcript on disk stays verbatim either way. To stay in dry run, save it before you update:

```bash
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

**Still a separate step:** choosing the engine. Enabling the plugin does not select it. Set `context.engine: local-attention-layer` and `compression.enabled: false`, as before.

### Directions for agents

An agent that installed the plugin had nothing telling it that one more step was needed. The plugin now ships a `local-attention-layer:setup` skill and an `after-install.md`. Both tell the agent to ask before it selects the engine, unless the user already asked for that, and give the commands, the checks and the undo. They are instructions to the agent, not a lock: Hermes's own approvals still decide what it may run.

### Also in this patch

- **A saved mode is always kept.** `dry_run` and `active` read as they did. A saved value that is neither (`off`, a typo) reads as dry run, the mode that leaves requests alone.
- **One default everywhere.** The engine, the manifest, `install.sh --status` and the Desktop half's fallbacks name the same default. `install.sh --apply-config` still writes `dry_run` unless you pass `--mode active`.
- **The first-load open is remembered** in the app's per-plugin storage and is separate from "Open the Slide Window when Hermes starts". A Desktop with no plugin storage, or one that cannot open the window, is left alone.
- **Tests:** five new ones cover the unset, saved and unreadable cases, the manifest and `install.sh --status`; the Desktop harness covers the first load, the next launch, and the two Desktops it skips. The unset, manifest, status and first-load checks fail on 0.4.2.

### Updating

- From GitHub: `hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <commit of v0.4.3> --force`, once per profile (`HERMES_HOME` set to that profile's folder). The GitHub release names the full commit.
- Restart the gateway, then use **Rescan** on the Desktop Plugins page so the app copies the new Desktop half. The Slide Window opens once after this update too.
- Settings and each chat's cursor carry over.

**Full Changelog**: [v0.4.2...v0.4.3](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.4.2...v0.4.3)

## Local Attention Layer 0.4.2

**Release Date:** December 17, 2026

### No more `/slide` conflict warnings in the gateway log

Hermes loads this plugin twice: once because it is enabled, and once because it is the context engine. Both loads registered `/slide`, so every agent build logged "Context engine 'local-attention-layer' tried to register command '/slide' which is already registered by a plugin." The command always worked. The second load now registers only the engine and `slide_fetch`, and the log stays quiet ([`024ed60`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/024ed60c48461723da6552e48247d1065e8fd7b2)).

**`/slide` still needs the plugin enabled:** `hermes plugins enable local-attention-layer`.

### Also in this patch

- **Tests:** one test loads the engine through Hermes's own `load_context_engine` and fails on the logged conflict; another checks that the engine loader's context gets the engine and no command. Both fail on 0.4.1 ([`024ed60`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/024ed60c48461723da6552e48247d1065e8fd7b2)).

### Updating

- From GitHub: `hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <commit of v0.4.2> --force`, once per profile (`HERMES_HOME` set to that profile's folder). The GitHub release names the full commit.
- Restart the gateway, then use **Rescan** on the Desktop Plugins page so the app copies the new Desktop half.
- Settings and each chat's cursor carry over.

**Full Changelog**: [v0.4.1...v0.4.2](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.4.1...v0.4.2)

## Local Attention Layer 0.4.1

**Release Date:** December 17, 2026

### Each request stays in its own profile

The Desktop routes and `/slide` now use only the profile Hermes bound to the request. Earlier versions opened any sibling profile a request named, so a request bound to one profile could read another profile's frame log, which quotes the start of each request, or change its state, even in a profile where the plugin was disabled ([`6122709`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/61227096fe2848f8c9a94abab3d78c8a090e8b89)).

**Update every profile that runs the plugin.**

### Also in this patch

- **Dashboard routes:** `status`, `frames`, `mode`, `slide` and `reset` refuse a profile other than the bound one with 403, whether it is named in the query or the body ([`6122709`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/61227096fe2848f8c9a94abab3d78c8a090e8b89)).
- **`/slide`:** it no longer searches other profiles for a chat. `/slide status` is read-only and says when this profile has not recorded the chat, and every reply names its profile ([`6122709`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/61227096fe2848f8c9a94abab3d78c8a090e8b89)).
- **Desktop:** requests no longer name a profile; `ctx.rest` already reaches the backend of the profile the plugin is scoped to. The Slide Window labels the chat with the profile the backend reports ([`6122709`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/61227096fe2848f8c9a94abab3d78c8a090e8b89)).
- **Tests:** a two-profile route test, a two-profile `/slide` test, and a Desktop check that no request names a profile ([`6122709`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/61227096fe2848f8c9a94abab3d78c8a090e8b89)).

### Updating

- From GitHub: `hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <commit of v0.4.1> --force`, once per profile (`HERMES_HOME` set to that profile's folder). The GitHub release names the full commit.
- Restart the gateway, then use **Rescan** on the Desktop Plugins page so the app copies the new Desktop half.
- Settings and each chat's cursor carry over.

**Full Changelog**: [v0.4.0...v0.4.1](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.4.0...v0.4.1)

## Local Attention Layer 0.4.0

**Release Date:** December 16, 2026

### The protocol is called slide

`/hop` is now `/slide` (`status`, `now`, `active`, `dry-run`, `reset`), and `/hop slide` is `/slide now`. The tool `hop_fetch` is now `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`. Nothing is registered under the old names. Chats, settings and data from earlier versions keep working: a header stored by 0.3.x is read in the new wording, and old log lines are listed by their new names ([`ec8e243`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/ec8e2434a6675e1b72160acda9062fc028ff3ec8)).

**Use `/slide` where you used `/hop`.**

### A Slide Window and a slide meter in Desktop

The Slide Window opens as a tab in the side panel, beside Overview, Files and Terminal, and hides when the side panel collapses. A slide meter under the composer shows the chat's fill and its slides; click it to show or hide the window. There is a settings page under Settings → Plugins, three command palette commands, and a shortcut (⌘⌥L) you can rebind ([`91b2a39`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/91b2a39356539214d9c9d1b647eea0cee422e9bc)).

### Also in this release

- **Desktop:** the Slide Window is built from the app's own components and theme colours. The earlier window used styles the app does not ship, so its borders, hovers and warning colours never showed. It refreshes only while it is on screen, with timers the app tracks ([`5addff3`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/5addff31ae2e97f6329085bef1a6b0ff0a978ace)).
- **Engine:** the truncation check no longer flags a gateway restart or a new turn. The first reading after the engine starts is a baseline, and the first request of a new turn is compared with the previous turn's first request. A real cut still flags, and a notice records its time and clears after three clean requests ([`d4235bb`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/d4235bbb3d0d30baab3af80a12a725809054b770)).
- **Log:** every slide names what armed it (`threshold`, `command`, `window`, `palette`, `compress`), every armed slide writes one `slide_armed` line, and every `frames.jsonl` line carries `ts` and the plugin `version` ([`d4235bb`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/d4235bbb3d0d30baab3af80a12a725809054b770)).
- **`/slide`:** `status` and `active` name the configured slide line instead of a fixed 80% ([`d4235bb`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/d4235bbb3d0d30baab3af80a12a725809054b770)).
- **Engine:** an attached image counts as a fixed stand-in (1,600 tokens), not as the characters of its data URL, so a vision result is not reported as a truncated prompt ([`743fd38`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/743fd38d156989eccd31aef21a3f727578aa4491)).
- **Marketplace:** a README written for the marketplace page, this changelog, the catalog description, and a 1200×600 banner ([`a98f63f`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/a98f63f8892e742e5188901eb81776f48f7417a5), [`bbbb160`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/bbbb1601451885aed4641bf45892cb246b8ec8ab), [`1b1eeaf`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/1b1eeaf7a1cdd160014c12ba1da5f0e6b3c5d405), [`169f7b8`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/169f7b8b5ca12dbf1d5ea8530c1199a9a8fb8007)).

**Full Changelog**: [v0.3.2...v0.4.0](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.3.2...v0.4.0)

## Local Attention Layer 0.3.2

**Release Date:** December 16, 2026

### The Hop Window opens on demand

Closing the Hop Window no longer turns the plugin's Desktop half off ([`f98f645`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/f98f6456ef7ebba67c20cba414fdeb1294a00341)).

**Full Changelog**: [v0.3.1...v0.3.2](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.3.1...v0.3.2)

## Local Attention Layer 0.3.1

**Release Date:** December 15, 2026

### `install.sh` leaves the rest of `config.yaml` alone

`install.sh --apply-config` no longer reads or writes `config.yaml` itself. It saves a timestamped backup, then sets each key with the `hermes` command that owns it, so it changes only those keys ([`94d7b63`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/94d7b63a757c22f64539e89bda40317b6285e088)).

Thanks to @teknium1 for the catalog review that asked for it ([#168177](https://github.com/NousResearch/hermes-agent/pull/168177)).

### Also in this patch

- **Tools:** `hop_fetch` is registered through `ctx.register_tool`, so the tool the manifest declares matches what the plugin registers ([`79de228`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/79de228348cb0484610cc8e280d6be02a1400b17)).
- **Settings:** when PyYAML is missing, settings are read with `ruamel.yaml`, which Hermes pins, instead of a private Hermes module ([`762ae1e`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/762ae1e1701469b4450ed16cb11a048bfeb6671f)).

**Full Changelog**: [v0.3.0...v0.3.1](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.3.0...v0.3.1)

## Local Attention Layer 0.3.0

**Release Date:** December 14, 2026

### ctx-hop is now Local Attention Layer

The catalog key, the manifest name and the engine name are `local-attention-layer`. An install that began as ctx-hop keeps its settings and the cursor of every chat it already cut ([`10ff7c1`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/10ff7c1034367425731260e850a93c515a58143e)).

**Set `context.engine: local-attention-layer`.**

### Also in this release

- **Settings:** settings are read from where Hermes keeps plugin settings (`plugins.entries.local-attention-layer.settings`), setting by setting ([`a4226a3`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/a4226a3a257f97f83f4b3ed785cdbb7f2db50780)).

**Full Changelog**: [v0.2.0...v0.3.0](https://github.com/Mesh-Node/ctx-hop-plugin/compare/v0.2.0...v0.3.0)

## ctx-hop 0.2.0

**Release Date:** December 11, 2026

### The first version in this repository

A stepped sliding attention window for Hermes: a context engine, the `/hop` command, dashboard routes and a Desktop pane. Nothing is summarized, and the transcript stays on disk ([`33c072e`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/33c072e88f969bee7e6a69479e886357045a66ab)).

### Also in this release

- **Engine:** slides are not reported as compressions ([`f68880b`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/f68880b36d3f5fa5b8b62aed3b4db6dc09a4f592)).
- **Docs:** the README is signed GarageAGI ([`d9eeba5`](https://github.com/Mesh-Node/ctx-hop-plugin/commit/d9eeba50c1eb4330f709f6891756b655e01f37f8)).
