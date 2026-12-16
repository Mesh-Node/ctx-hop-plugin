# Local Attention Layer

Signed GarageAGI.

A sliding attention window for Hermes 1.0.0 and later, packaged as one plugin: a `ContextEngine`, the `/slide` slash command, a dashboard API (`dashboard/plugin_api.py`) and a Desktop half with a slide meter, a Slide Window in the side panel and a settings page (`desktop/plugin.js`). It uses documented plugin hooks only, so `hermes update` leaves it in place.

The transcript on disk is the memory. The request Hermes sends is the attention frame. This plugin never rewrites the transcript; it chooses which stored rows each request carries.

Local means the decision and the cut both run on the machine Hermes runs on. No model is asked and no network call is made.

The protocol it implements is called slide: the command is `/slide`, the tool is `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`. Earlier versions used other names; see [Upgrading from an earlier version](#upgrading-from-an-earlier-version).

## How it works

| Term | Meaning |
|---|---|
| Cursor | The first stored row the frame keeps. Rows before it stay on disk. |
| Boundary | The last row that existed when the frame was cut. |
| Carried tail | Rows from the cursor to the boundary. A tool result over 500 estimated tokens is sent as a stub that names its `message_uid`. |
| Live work | Rows after the boundary. Always sent verbatim. |
| Header | One user-role message with Task, Continue and the `@session:<profile>/<id>` pointer. Rendered at the cut, stored, and replayed byte for byte. |

1. **Trigger.** After every provider response, `update_from_response()` compares the peak billed `prompt_tokens` with the window: `peak * 5 > context_length * 4`. Exactly 80% stays under. A reading the request cannot explain is held for one call; a reading that suggests the provider cut the prompt is logged.
2. **Cut.** The next `select_context()` call picks a new cursor and boundary. It walks back from the newest row, pricing large tool results as stubs, until `min(overlap_max_tokens, overlap_max_fraction * context_length)` is spent (16,384 tokens on a 65,536 window). A request that ends on tool results is mid-turn: that newest tool group is live work and stays verbatim.
3. **Replay.** Every later request is system prompt, header, carried tail, live work. Between two cuts the request only grows at its end, so the provider's prompt cache keeps its prefix.
4. **Reach back.** `slide_fetch(session_id, message_uid)` reads the exact stored row. The header and every stub name it.
5. **Faults.** If the frame cannot be built, the engine sends a bounded tail (system prompt plus the newest whole groups inside the overlap budget). A fault never sends the full transcript once a session has been cut.
6. **Dry run.** `mode: dry_run` computes and logs the same frame in a separate shadow state and returns the request unchanged.

State lives in `<hermes_home>/local-attention-layer/state.sqlite3`. One line per provider call goes to `<hermes_home>/local-attention-layer/frames.jsonl`.

## Requirements in `config.yaml`

```yaml
context:
  engine: local-attention-layer     # loads the engine
compression:
  enabled: false                    # nothing is summarized; the frame is the only shrink
plugins:
  enabled: [local-attention-layer]  # registers /slide and the dashboard routes
  entries:
    local-attention-layer:
      settings:
        mode: dry_run               # or: active
```

`install.sh --apply-config` sets these with the Hermes commands that own them, after saving a backup of `config.yaml`:

```bash
hermes plugins enable local-attention-layer --no-allow-tool-override
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

Each command changes its own key and keeps the rest of the file, comments included.

`slide_fetch` is offered to the model only on platforms whose toolset list includes `context_engine` (`platform_toolsets` in `config.yaml`).

### Settings

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `dry_run` | `dry_run` logs the frame it would cut and sends every request unchanged. `active` sends the frame. |
| `ratio_num`, `ratio_den` | `4`, `5` | The trigger line as a fraction of the window: 4/5 is 80%. |
| `overlap_max_tokens` | `20000` | Token ceiling for the tail carried across a cut. |
| `overlap_max_fraction` | `0.25` | The same ceiling as a fraction of the window. The smaller of the two applies. |
| `tool_stub_threshold_tokens` | `500` | A carried tool result above this estimate is sent as a stub. |

Each setting is read from the first of these places that sets it:

1. `plugins.entries.local-attention-layer.settings`, where Hermes keeps plugin settings. The Desktop plugin settings and `hermes plugins config local-attention-layer` write here.
2. `local_attention_layer:`, a section of its own. `hermes config set local_attention_layer.mode active` writes here.
3. The section an install from before 0.3.0 used, which is still read (see [Upgrading](#upgrading-from-an-earlier-version)).

They are read setting by setting, so changing one in the editor leaves the others where they were set. Hermes's settings editor shows only what was set through it: a mode set in a section shows there as the default.

## Quick start (dry run on a `work` profile)

```bash
./install.sh --profile work --apply-config --mode dry_run   # symlink + config, with a timestamped backup
./install.sh --profile work --status
tail -f ~/.hermes/profiles/work/local-attention-layer/frames.jsonl
```

The gateway reads plugins and config at start, so a running gateway needs a restart to pick the plugin up.

In chat, `/slide`:
- `/slide status` shows mode, peak tokens against the 80% line, cursor and any truncation warning
- `/slide active` and `/slide dry-run` switch the current session
- `/slide now` arms a cut for the next provider call
- `/slide reset` clears the session's frame and counters

A manual `/compress` (and the desktop's `/new` inside a Bot Chat, which Hermes turns into a compress) arms a cut and leaves the transcript as it is.

## Reading `frames.jsonl`

| Event | When | Fields worth reading |
|---|---|---|
| `usage` | after each response | `prompt_tokens`, `frame_prompt_tokens` (dry run: what the shadow frame would have been billed), `ratio`, `decision`, `trusted`, `truncation_reason`, `pending_slide` |
| `slide_armed` | a slide is armed for the next call | `source`: `threshold` (a request passed the line), `command` (`/slide now`), `window` (the Slide Window), `palette` (the command palette) or `compress` (Hermes called `compress()`); `shadow` in dry run |
| `frame` | each request once a session has a frame | `did_slide`, `slide_reason` (the `source` that armed it, or `cursor_lost`), `dropped_msg_count`, `stubbed_tool_count`, `est_full_tokens`, `est_frame_tokens`, `align` |
| `frame_detached` | a fork's request (background review) | `emergency` when the parent frame could not be applied |
| `select_error` | the frame could not be built | `error`, `emergency_tail` |

Every line carries `ts` and the plugin `version` that wrote it. Lines from 0.3.x have no `version`; their `slide_reason` is `pending`, a `compress()` call wrote `compress_requested`, and a slide 0.3.x armed shows `armed` when it is cut.

In `align`, `mapped` should equal `request_rows` minus any prefill rows, and `unmapped` should equal the number of prefill rows.

`truncation_reason` flags a reading that suggests the provider cut the prompt: billed tokens fell, or held, while the request grew. Providers also bill reasoning the request text does not show, so the first reading after the engine starts (a gateway restart, a rebuilt agent) is a baseline, and the first call of a new turn is compared with the previous turn's first call. A flag clears after three clean readings.

## In the Desktop app

The engine runs in the gateway; the Desktop app shows it and steers it.

- **Slide meter.** Under the composer, a small meter reads the focused chat's fill, for example `39% · 2 slides`, with `dry run` added while the chat is in dry run. It appears once the engine has seen the chat. Click it to show or hide the Slide Window.
- **Slide Window.** A tab in the side panel, beside Overview, Files and Terminal; in the classic layout, a tab in the main workspace. It shows the chat's fill against the slide line, a switch between active and dry run, a button that arms one slide for the next call, the frame's numbers (messages sent, messages left on disk, stubbed tool results) and recent activity, in the app's own components and theme colours. It hides when the side panel collapses, and it polls only while it is on screen. Closing its tab closes only the tab: the meter, the commands and the engine stay.
- **Commands.** The command palette has *Toggle Slide Window*, *Slide this chat on its next call* and *Switch this chat between active and dry run*. ⌘⌥L (Ctrl+Alt+L) toggles the Slide Window; change it under Keybinds.
- **Settings.** Settings → Plugins → Local Attention Layer turns the meter off or on and can open the Slide Window when Hermes starts. These two preferences are kept in the app's local storage. Its Agent settings page holds the engine's settings (mode, slide line, overlap budget).

After installing a new version, use Rescan on the Plugins page, or restart the app, so the app copies the new `desktop/` half.

## Installing on another node

Install one reviewed commit, then turn the engine on in dry run. `<sha>` is the full 40-character commit SHA you were given; a branch, tag or short SHA is refused.

```bash
hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <sha> --enable
hermes config set context.engine local-attention-layer
hermes config set compression.enabled false
hermes config set plugins.entries.local-attention-layer.settings.mode dry_run
```

Restart the gateway afterwards so it loads the plugin. Leave `mode` at `dry_run` until the shadow cuts in `local-attention-layer/frames.jsonl` look right.

What this plugin does on a machine: no network calls, no shell commands, no child processes, no credentials, no telemetry, no self-update. It reads the session transcript through the Hermes store and writes only `state.sqlite3` and `frames.jsonl` in its data folder, `<hermes_home>/local-attention-layer/`. `frames.jsonl` holds the frame header text, which quotes the start of the user's request. In `active` mode it changes which stored rows each outgoing request carries.

## Upgrading from an earlier version

### From 0.3.x

0.4.0 renamed the protocol from ctx-hop to slide. `/hop` is now `/slide` (`/hop slide` is `/slide now`), the tool `hop_fetch` is now `slide_fetch`, and the markers inside a frame read `[slide frame` and `[slide stub:`. Nothing is registered under the old names. Install the new commit and restart the gateway; no setting changes.

A session cut under 0.3.x keeps its cursor. Its stored header is read in the new wording, so its next request changes in those words only, once. Lines already in `frames.jsonl` keep the event name `hop_fetch`; the Slide Window lists them as `slide_fetch`.

### From 0.2.0 and earlier (ctx-hop)

Versions through 0.2.0 were named ctx-hop: the plugin folder was `plugins/ctx-hop`, the engine was `context.engine: ctx-hop`, the settings sat under `ctx_hop:` and the data folder was `<hermes_home>/ctx-hop/`. From a normal terminal, once per profile (set `HERMES_HOME` for a profile other than the default):

```bash
hermes plugins install https://github.com/Mesh-Node/ctx-hop-plugin --ref <sha> --enable
hermes config set context.engine local-attention-layer
hermes plugins remove ctx-hop
```

Then restart the gateway. Two things are left where they are, and both keep working:

- **Settings.** A `ctx_hop:` section is still read, setting by setting, for anything not set in the two newer places (see [Settings](#settings)), so a profile set to `ctx_hop.mode: active` stays active.
- **Data.** A home that already holds `ctx-hop/state.sqlite3` and has no `local-attention-layer/` folder keeps using `ctx-hop/`. A session that was already cut keeps its cursor and its header, and its next request is the same frame. Nothing is moved or copied.

To finish the move by hand, stop the gateway, rename the folder `ctx-hop` to `local-attention-layer`, and rename the section `ctx_hop:` to `local_attention_layer:`. `install.sh --apply-config` deletes a `plugins/ctx-hop` symlink it made earlier, since `hermes plugins remove` leaves a link that points outside the plugins folder. It leaves the `ctx_hop:` section, and a copy installed by `hermes plugins install`, as they are. `plugins.enabled` can keep the name `ctx-hop` after that link is gone; no plugin is installed under it, so nothing loads.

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

`run_tests.sh` unsets `HERMES_HOME`; every test builds a scratch home. `tests/e2e_wire.py` starts a local scripted model endpoint on a free port, runs real turns with the real store and the real `read_file` and `slide_fetch` tools, and checks what Hermes put on the wire. `tests/test_upgrade_from_earlier_versions.py` covers a home that began under an earlier version. `tests/test_settings_sources.py` saves settings with Hermes's own writer and reads them back through the engine. `tests/test_install_sh_config.py` runs `install.sh --apply-config` and checks that only its own keys change. The install.sh tests point it at `tests/hermes_cli_standin.py`, which runs Hermes's own `config get` and `config set` code and records `plugins enable`; `LAL_HERMES_REAL_ENABLE=1` runs Hermes's enable as well, and each scratch home then prepares Hermes's isolated runtime (about 700 MB).


## License

MIT. See [LICENSE](LICENSE).

## About

Made by Mark Snow Jr at GarageAGI. Local Attention Layer is an independent community plugin and is not affiliated with or endorsed by Nous Research.
