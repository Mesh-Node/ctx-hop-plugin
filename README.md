# Local Attention Layer

Signed GarageAGI.

A sliding attention window for Hermes 1.0.0 and later, packaged as one plugin: a `ContextEngine`, the `/hop` slash command, a dashboard API (`dashboard/plugin_api.py`) and a Desktop status chip with a Hop Window (`desktop/plugin.js`). It uses documented plugin hooks only, so `hermes update` leaves it in place.

The transcript on disk is the memory. The request Hermes sends is the attention frame. This plugin never rewrites the transcript; it chooses which stored rows each request carries.

Local means the decision and the cut both run on the machine Hermes runs on. No model is asked and no network call is made.

The plugin was named ctx-hop through version 0.2.0. ctx-hop is still the name of the protocol it implements, which is why the command is `/hop`, the tool is `hop_fetch`, and the markers inside a frame read `[ctx-hop attention frame` and `[ctx-hop stub:`. See [Upgrading from ctx-hop](#upgrading-from-ctx-hop).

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
4. **Reach back.** `hop_fetch(session_id, message_uid)` reads the exact stored row. The header and every stub name it.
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
  enabled: [local-attention-layer]  # registers /hop and the dashboard routes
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

`hop_fetch` is offered to the model only on platforms whose toolset list includes `context_engine` (`platform_toolsets` in `config.yaml`).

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
3. `ctx_hop:`, that section's name through 0.2.0.

They are read setting by setting, so changing one in the editor leaves the others where they were set. Hermes's settings editor shows only what was set through it: a mode set in a section shows there as the default.

## Quick start (dry run on `hop64`)

```bash
./install.sh --profile hop64 --apply-config --mode dry_run   # symlink + config, with a timestamped backup
./install.sh --profile hop64 --status
tail -f ~/.hermes/profiles/hop64/local-attention-layer/frames.jsonl
```

The gateway reads plugins and config at start, so a running gateway needs a restart to pick the plugin up.

In chat, `/hop`:
- `/hop status` shows mode, peak tokens against the 80% line, cursor and any truncation warning
- `/hop active` and `/hop dry-run` switch the current session
- `/hop slide` arms a cut for the next provider call
- `/hop reset` clears the session's frame and counters

A manual `/compress` (and the desktop's `/new` inside a Bot Chat, which Hermes turns into a compress) arms a cut and leaves the transcript as it is.

## Reading `frames.jsonl`

| Event | When | Fields worth reading |
|---|---|---|
| `usage` | after each response | `prompt_tokens`, `frame_prompt_tokens` (dry run: what the shadow frame would have been billed), `ratio`, `decision`, `trusted`, `truncation_reason`, `pending_slide` |
| `frame` | each request once a session has a frame | `did_slide`, `slide_reason` (`pending` or `cursor_lost`), `dropped_msg_count`, `stubbed_tool_count`, `est_full_tokens`, `est_frame_tokens`, `align` |
| `frame_detached` | a fork's request (background review) | `emergency` when the parent frame could not be applied |
| `select_error` | the frame could not be built | `error`, `emergency_tail` |
| `compress_requested` | Hermes called `compress()` | `shadow` |

In `align`, `mapped` should equal `request_rows` minus any prefill rows, and `unmapped` should equal the number of prefill rows.

## In the Desktop app

The engine runs in the gateway, so the Desktop app is only a view of it. The status-bar chip reads `Hop <fill>%` for the focused chat, with the slide count and `ACT` or `DRY` once the engine has seen the session. Click the chip, or run **Local Attention Layer: Open Hop Window** from the command palette, to open the Hop Window: fill against the window, the cut line, the cursor, the recent frame log, and buttons to switch the chat's mode or arm one slide for the next call.

Closing the Hop Window closes that tile only. The chip stays, and the engine keeps framing requests. A Desktop app without `host.openWorkspace` gets the Hop Window as a docked pane instead; there, closing the pane turns off the plugin's Desktop half, and Capabilities → Plugins turns it back on.

After installing a new version, use Rescan in Capabilities → Plugins, or restart the app, so the app copies the new `desktop/` half.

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

## Upgrading from ctx-hop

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
./run_tests.sh                    # 68 tests, including two that drive a real AIAgent turn loop
./run_tests.sh -k "d1_ or d4_"    # pytest arguments pass through
./run_tests.sh --e2e active 600   # the end-to-end script alone, with its request-by-request report
./run_tests.sh --e2e dry_run
```

`run_tests.sh` unsets `HERMES_HOME`; every test builds a scratch home. `tests/e2e_wire.py` starts a local scripted model endpoint on a free port, runs real turns with the real store and the real `read_file` and `hop_fetch` tools, and checks what Hermes put on the wire. `tests/test_upgrade_from_ctx_hop.py` covers a home that began under the old name. `tests/test_settings_sources.py` saves settings with Hermes's own writer and reads them back through the engine. `tests/test_install_sh_config.py` runs `install.sh --apply-config` and checks that only its own keys change. The install.sh tests point it at `tests/hermes_cli_standin.py`, which runs Hermes's own `config get` and `config set` code and records `plugins enable`; `LAL_HERMES_REAL_ENABLE=1` runs Hermes's enable as well, and each scratch home then prepares Hermes's isolated runtime (about 700 MB).

`docs/FIX-REPORT.md` records the defects found in version 0.1.0, the fixes in 0.2.0 and how to verify each. It uses the names the plugin had then.

## License

MIT. See [LICENSE](LICENSE).

## About

Made by Mark Snow Jr at GarageAGI. Local Attention Layer is an independent community plugin and is not affiliated with or endorsed by Nous Research.
