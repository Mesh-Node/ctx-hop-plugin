![Local Attention Layer for Hermes](https://raw.githubusercontent.com/Mesh-Node/ctx-hop-plugin/bbbb1601451885aed4641bf45892cb246b8ec8ab/docs/media/banner.png)

# Local Attention Layer

Signed GarageAGI.

**Unbounded context, through a local attention layer: the transcript on disk has no length limit, and each request is the window the model needs.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
[![Hermes >= 1.0.0](https://img.shields.io/badge/Hermes-%E2%89%A5%201.0.0-6f42c1)](https://github.com/NousResearch/hermes-agent)
[![Runs locally](https://img.shields.io/badge/runs-locally-2ea44f)](#what-it-does-on-your-machine)

Local Attention Layer is a context engine for [Hermes Agent](https://github.com/NousResearch/hermes-agent). The transcript on disk is the memory; the request Hermes sends is the attention frame. When a chat's requests pass a line you choose (80% of the model's context window by default), it slides: the next request carries a frame, which is the newest messages plus a short header that points to everything before them, instead of the whole history. Nothing is summarized and nothing is deleted. The full transcript stays in Hermes's store, and the model reads any earlier message back with one tool call.

The decision and the cut both run on your machine. No model is asked, and no network call is made. It ships as one plugin: the engine, the `/slide` command, a dashboard API and a Desktop half.

## What you get

- **Chats that keep going.** A long session slides instead of overflowing the model's window or being summarized away.
- **Nothing lost.** Every message stays verbatim on disk. `slide_fetch` reads any of them back, page by page.
- **A cache that holds.** Between two slides a request only grows at its end, so the provider's prompt cache keeps its prefix.
- **A view of it in the Desktop app.** A slide meter under the composer, and a Slide Window in the side panel with the chat's fill, its slides and recent activity.
- **Dry run when you want it.** Set `mode` to `dry_run` to watch the slides it would take, with every request left as it is.

## Install

Install it from the Hermes Marketplace (search for **Local Attention Layer**), or from a terminal:

```bash
hermes plugins install local-attention-layer --enable
```

Then make it the context engine and turn compression off (the frame is the only shrink):

```bash
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
```

Restart the gateway so it loads the plugin, and in the Desktop app use **Rescan** on the Plugins page (or restart the app). The first time the Desktop app loads the plugin it opens the Slide Window in the side panel, once.

From 0.4.3 a profile with no saved `mode` runs active: once it is the context engine, a chat that passes the slide line gets the frame. To watch first, save dry run before you select the engine, and read the slides it would take in `local-attention-layer/frames.jsonl`:

```bash
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

One chat switches either way from the Slide Window or with `/slide active` and `/slide dry-run`.

### Asking an agent to do it

Once the plugin is enabled, tell your agent: *Set up Local Attention Layer*. It has a bundled skill for this, `local-attention-layer:setup`: it reads the current settings, asks before it changes them unless you already told it to, selects the engine, and tells you what to check in a new chat. It also has the steps to undo it. `after-install.md` gives the short version to an agent that has only installed the plugin.

To install one exact commit from GitHub instead, pass its full 40-character SHA (a branch, tag or short SHA is refused):

```bash
hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <sha> --enable
```

For each profile other than the default, run the same commands with `HERMES_HOME` set to that profile's folder.

## Using it

### In the Desktop app

The engine runs in the gateway; the Desktop app shows it and steers it.

- **Slide meter.** Under the composer, a small meter reads the focused chat's fill, for example `39% · 2 slides`, with `dry run` added while the chat is in dry run. It appears once the engine has seen the chat. Click it to show or hide the Slide Window.
- **Slide Window.** A tab in the side panel, beside Overview, Files and Terminal; in the classic layout, a tab in the main workspace. It shows the chat's fill against the slide line, a switch between active and dry run, a button that arms one slide for the next call, the frame's numbers (messages sent, messages left on disk, stubbed tool results) and recent activity, in the app's own components and theme colours. It hides when the side panel collapses, and it polls only while it is on screen. Closing its tab closes only the tab: the meter, the commands and the engine stay.
- **Commands.** The command palette has *Toggle Slide Window*, *Slide this chat on its next call* and *Switch this chat between active and dry run*. ⌘⌥L (Ctrl+Alt+L) toggles the Slide Window; change it under Keybinds.
- **Settings.** Settings → Plugins → Local Attention Layer turns the meter off or on and can open the Slide Window when Hermes starts. These two preferences are kept in the app's per-plugin storage, with a note that the first load already opened the window. Its Agent settings page holds the engine's settings (mode, slide line, overlap budget).

### In any chat

- `/slide status` shows the chat's mode, its peak against the slide line, its cursor and any truncation notice.
- `/slide active` and `/slide dry-run` switch the chat.
- `/slide now` arms one slide for the chat's next request.
- `/slide reset` clears the chat's frame and counters.

A manual `/compress` (and the Desktop's `/new` inside a Bot Chat, which Hermes turns into a compress) arms a slide and leaves the transcript as it is.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `active` | `active` sends the frame. `dry_run` logs the frame it would cut and sends every request unchanged. A saved value that is neither is read as `dry_run`. |
| `ratio_num`, `ratio_den` | `4`, `5` | The slide line as a fraction of the window: 4/5 is 80%. |
| `overlap_max_tokens` | `20000` | Token ceiling for the messages carried across a slide. |
| `overlap_max_fraction` | `0.25` | The same ceiling as a fraction of the window. The smaller of the two applies. |
| `tool_stub_threshold_tokens` | `500` | A carried tool result above this estimate is sent as a stub that names where it is stored. |

Each setting is read from the first of these places that sets it:

1. `plugins.entries.local-attention-layer.settings`, where Hermes keeps plugin settings. The Agent settings page and `hermes plugins config local-attention-layer` write here.
2. `local_attention_layer:`, a section of its own in `config.yaml`. `hermes config set local_attention_layer.mode active` writes here.
3. The section an install from before 0.3.0 used, which is still read (see [Upgrading](#upgrading-from-an-earlier-version)).

They are read setting by setting, so changing one in the editor leaves the others where they were set. Hermes's settings editor shows only what was set through it: a mode set in a section shows there as the default.

Settings are read when an agent is built, so restart the gateway after changing them. A chat's mode set from the Slide Window or with `/slide` is kept per chat in the plugin's state.

## How it works

The protocol is called slide: the command is `/slide`, the tool is `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`. Earlier versions used other names; see [Upgrading](#upgrading-from-an-earlier-version).

| Term | Meaning |
|---|---|
| Cursor | The first stored message the frame keeps. Messages before it stay on disk. |
| Boundary | The last message that existed when the frame was cut. |
| Carried tail | Messages from the cursor to the boundary. A tool result over 500 estimated tokens is sent as a stub that names its `message_uid`. |
| Live work | Messages after the boundary. Always sent verbatim. |
| Header | One user-role message with Task, Continue and the `@session:<profile>/<id>` pointer. Rendered at the cut, stored, and replayed byte for byte. |

1. **Trigger.** After every provider response, the engine compares the peak billed `prompt_tokens` with the window: a slide is armed for the next request when `peak * ratio_den > context_length * ratio_num`. At the default 4/5, exactly 80% stays under. A reading the request cannot explain is held for one call; a reading that suggests the provider cut the prompt is logged.
2. **Cut.** The next request gets a new cursor and boundary. The engine walks back from the newest message, pricing large tool results as stubs, until `min(overlap_max_tokens, overlap_max_fraction * context_length)` is spent (16,384 tokens on a 65,536 window). A request that ends on tool results is mid-turn: that newest tool group is live work and stays verbatim.
3. **Replay.** Every later request is system prompt, header, carried tail and live work. Between two cuts the request only grows at its end.
4. **Reach back.** `slide_fetch(session_id, message_uid)` reads the exact stored message. The header and every stub name it.
5. **Faults.** If the frame cannot be built, the engine sends a bounded tail: the system prompt plus the newest whole message groups inside the overlap budget. Once a chat has been cut, a fault never sends its full transcript.
6. **Dry run.** `mode: dry_run` computes and logs the same frame in a separate shadow state, and sends the request unchanged.

The engine also watches for a provider that cuts a prompt without saying so: billed tokens that fall, or hold, while the request's text grew. An attached image counts as a fixed stand-in, not as the characters of its data URL. Providers also bill reasoning that the request text does not show, so the first reading after the engine starts is a baseline, and the first request of a new turn is compared with the previous turn's first request. A notice clears after three clean requests.

## What it does on your machine

- It reads the chat's transcript through Hermes's own store, and `slide_fetch` reads stored messages back from that same store. The frame names the session to read.
- It writes only two files, both in `<hermes_home>/local-attention-layer/`: `state.sqlite3` (each chat's cursor, mode and counters) and `frames.jsonl` (the log described below). `frames.jsonl` holds each frame's header text, which quotes the start of your request.
- In active mode it changes which stored messages each outgoing request carries. It never rewrites the transcript.
- It adds local routes to the Hermes dashboard API under `/api/plugins/local-attention-layer/`: `status` and `frames` to read; `mode`, `slide` (arm one slide) and `reset` to write. The Desktop half uses them.
- It stays in one profile. Each route and each `/slide` command uses the profile Hermes bound to it, and only that profile's two files. A request that names another profile is refused, and `/slide` never looks in another profile for a chat.
- The Desktop half keeps its two preferences in the app's per-plugin storage.
- No network calls, shell commands, child processes, credentials, telemetry or self-update.

## Compatibility

- Hermes 1.0.0 or later; tested on 1.0.5 and 1.0.6. The window size comes from Hermes, and the trigger reads the prompt tokens the provider bills.
- The agent half is plain Python with no dependencies of its own.
- The Slide Window opens with `host.openWorkspace`. On a Desktop build without it, the meter and the commands still work, and opening the window shows a notice to update Hermes Desktop.
- Set `compression.enabled` to `false`: the frame is the only shrink, and nothing is summarized.

## Troubleshooting

- **No meter under the composer, or the Slide Window says "Not framed yet".** The engine records a chat on its first request, so send one. If it stays empty, check that this agent's `context.engine` is `local-attention-layer` (`hermes config get context.engine`) and that the gateway was restarted after you set it. The meter can be switched off in Settings → Plugins → Local Attention Layer.
- **`/slide status` says the chat is not recorded in this profile.** The command runs in the profile Hermes bound to it, and that profile has no frame for the chat yet. It records one on the chat's first request in that profile.
- **`/slide` is not recognized.** The plugin must be enabled as well as set as the engine: `hermes plugins enable local-attention-layer`, then restart the gateway.
- **A new version does not show in the app.** Use Rescan on the Plugins page, or restart the app, so the app copies the new `desktop/` half.
- **The model never calls `slide_fetch`.** It is offered only on platforms whose toolset list includes `context_engine` (`platform_toolsets` in `config.yaml`).
- **A truncation notice.** A request billed fewer tokens than the one it is compared with, while carrying more text. With a local model server, check that the context size it loaded is at least the window Hermes uses: a server that loaded less may cut the prompt without saying so. The notice clears after three clean requests.

## Reading `frames.jsonl`

| Event | When | Fields worth reading |
|---|---|---|
| `usage` | after each response | `prompt_tokens`, `frame_prompt_tokens` (dry run: what the shadow frame would have been billed), `ratio`, `decision`, `trusted`, `truncation_reason`, `pending_slide` |
| `slide_armed` | a slide is armed for the next request | `source`: `threshold` (a request passed the line), `command` (`/slide now`), `window` (the Slide Window), `palette` (the command palette) or `compress` (Hermes called `compress()`); `shadow` in dry run |
| `frame` | each request once a chat has a frame | `did_slide`, `slide_reason` (the `source` that armed it, or `cursor_lost`), `dropped_msg_count`, `stubbed_tool_count`, `est_full_tokens`, `est_frame_tokens`, `align` |
| `slide_fetch` | the model read a stored message | `message_uid` or `row_id`, `offset`, `returned_chars`, `total_chars`, `truncated`, `success` |
| `frame_detached` | a fork's request (background review) | `emergency` when the parent frame could not be applied |
| `select_error` | the frame could not be built | `error`, `emergency_tail` |

Every line carries `ts` and the plugin `version` that wrote it. In `align`, `mapped` should equal `request_rows` minus any prefill rows, and `unmapped` should equal the number of prefill rows.

Lines from 0.3.x have no `version`: their `slide_reason` is `pending`, a `compress()` call wrote `compress_requested`, fetches were logged as `hop_fetch`, and a slide 0.3.x armed shows `armed` when it is cut.

## Upgrading from an earlier version

### From 0.3.x

0.4.0 renamed the protocol from ctx-hop to slide. `/hop` is now `/slide` (`/hop slide` is `/slide now`), the tool `hop_fetch` is now `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`. Nothing is registered under the old names. Install the new commit and restart the gateway; no setting changes.

A chat cut under 0.3.x keeps its cursor. Its stored header is read in the new wording, so its next request changes in those words only, once. Lines already in `frames.jsonl` keep the event name `hop_fetch`; the Slide Window lists them as `slide_fetch`.

### From 0.2.0 and earlier (ctx-hop)

Versions through 0.2.0 were named ctx-hop: the plugin folder was `plugins/ctx-hop`, the engine was `context.engine: ctx-hop`, the settings sat under `ctx_hop:` and the data folder was `<hermes_home>/ctx-hop/`. From a normal terminal, once per profile:

```bash
hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <sha> --enable
hermes config set context.engine local-attention-layer
hermes plugins remove ctx-hop
```

Then restart the gateway. Two things are left where they are, and both keep working:

- **Settings.** A `ctx_hop:` section is still read, setting by setting, for anything not set in the two newer places (see [Settings](#settings)), so a profile set to `ctx_hop.mode: active` stays active.
- **Data.** A home that already holds `ctx-hop/state.sqlite3` and has no `local-attention-layer/` folder keeps using `ctx-hop/`. A chat that was already cut keeps its cursor and its header, and its next request is the same frame. Nothing is moved or copied.

To finish the move by hand, stop the gateway, rename the folder `ctx-hop` to `local-attention-layer`, and rename the section `ctx_hop:` to `local_attention_layer:`. `install.sh --apply-config` deletes a `plugins/ctx-hop` symlink it made earlier, since `hermes plugins remove` leaves a link that points outside the plugins folder. `plugins.enabled` can keep the name `ctx-hop` after that link is gone; no plugin is installed under it, so nothing loads.

## From a clone

`install.sh` links a clone into a profile. With `--apply-config` it saves a timestamped backup of `config.yaml`, then sets the keys with the Hermes commands that own them:

```bash
hermes plugins enable local-attention-layer --no-allow-tool-override
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

Each command changes its own key and keeps the rest of the file, comments included.

```bash
git clone https://github.com/Mesh-Node/ctx-hop-plugin ~/Projects/local-attention-layer
cd ~/Projects/local-attention-layer
./install.sh --profile work --apply-config --mode dry_run   # symlink + config, with a timestamped backup
./install.sh --profile work --status
tail -f ~/.hermes/profiles/work/local-attention-layer/frames.jsonl
```

Leave out `--profile` for the default profile. The gateway reads plugins and config at start, so restart it afterwards.

## Installing on Omarchy (Arch Linux)

```bash
git clone <repo-url> ~/Projects/local-attention-layer
cd ~/Projects/local-attention-layer
./install.sh --apply-config --mode dry_run
```

## Running tests

```bash
./run_tests.sh                    # the whole suite, including two that drive a real AIAgent turn loop
./run_tests.sh -k "d1_ or d4_"    # pytest arguments pass through
./run_tests.sh --e2e active 600   # the end-to-end script alone, with its request-by-request report
./run_tests.sh --e2e dry_run
```

`run_tests.sh` unsets `HERMES_HOME`; every test builds a scratch home. `tests/e2e_wire.py` starts a local scripted model endpoint on a free port, runs real turns with the real store and the real `read_file` and `slide_fetch` tools, and checks what Hermes put on the wire. `tests/test_slide_telemetry.py` covers the truncation check, what armed each slide and the version on every line. `tests/test_desktop_half.py` runs the Desktop half in Node against stand-ins for the SDK and React, and checks that it uses only theme colours and the app's own utility classes. `tests/test_upgrade_from_earlier_versions.py` covers a home that began under an earlier version. `tests/test_settings_sources.py` saves settings with Hermes's own writer and reads them back through the engine. `tests/test_install_sh_config.py` runs `install.sh --apply-config` and checks that only its own keys change.

## License

MIT. See [LICENSE](LICENSE).

## About

Made by Mark Snow Jr at GarageAGI. Local Attention Layer is an independent community plugin and is not affiliated with or endorsed by Nous Research. See [CHANGELOG.md](CHANGELOG.md) for what changed in each version.
