# ctx-hop plugin: fix report, 0.1.0 to 0.2.0

Note: this plugin has been named local-attention-layer since 0.3.0. This report is kept as written, with the names and paths the plugin had at 0.2.0.

Date: 2026-12-10
Hermes under test: `~/.hermes/hermes-agent`, tag v1.0.0, commit `2e0157dd93`
Audience: an agent asked to verify this fix independently. Everything needed is on this Mac at the paths below.

## 1. Summary

Version 0.1.0 of the plugin passed its own 14 tests, and its active mode did nothing in a real Hermes turn: the slide counter went up and the request stayed the same size. Six further defects sat behind that one. Version 0.2.0 rewrites the frame logic (`frame.py`, `engine.py`, `state.py`) and replaces the tests with ones that feed the engine what Hermes really sends.

Measured on 0.2.0:

- `./run_tests.sh`: 44 passed.
- The same regression tests run against the 0.1.0 source: 17 failed, 2 passed.
- A real `AIAgent` turn loop with the real store and tools, on a 65,536-token window: two cuts, 55,611 to 5,747 tokens at the first, largest request 84.9% of the window, 25 consecutive in-frame requests with an unchanged prefix, and all 84 transcript rows still verbatim on disk.

The live Hermes home was left as it was: the plugin is not installed, and `~/.hermes/config.yaml` and `~/.hermes/profiles/hop64/config.yaml` keep their modification times of 2026-12-09 08:46 and 2026-12-08 21:56.

## 2. Where everything is

| Path | What |
|---|---|
| `~/Projects/ctx-hop-plugin/` | The plugin, version 0.2.0 |
| `~/Projects/ctx-hop-plugin/run_tests.sh` | Test runner. Unsets `HERMES_HOME`; every test uses a scratch home |
| `~/Projects/ctx-hop-plugin/tests/e2e_wire.py` | End-to-end script: real agent, scripted local model endpoint, self-checking |
| `~/Projects/ctx-hop/plugin-review/orig-2026-12-10/` | Snapshot of 0.1.0 as the other agent delivered it |
| `~/Projects/ctx-hop/plugin-review/fix-0.1.0-to-0.2.0.diff` | Unified diff, 0.1.0 to 0.2.0 |
| `~/Projects/ctx-hop/plugin-review/probe_original.py` | Reproduces each 0.1.0 defect on the snapshot |
| `~/Projects/ctx-hop/plugin-review/run_new_tests_on_original.sh` | Runs the 0.2.0 regression tests against the 0.1.0 source |
| `~/Projects/ctx-hop/plugin-review/evidence/` | Output of every run quoted in this report |

## 3. How to verify

Three commands. Each builds its own scratch Hermes home.

```bash
cd ~/Projects/ctx-hop-plugin

# A. The suite. Expect: "44 passed".
./run_tests.sh

# B. The end-to-end script, three ways. Expect "ALL CHECKS PASSED" each time (22, 21 and 14 checks).
./run_tests.sh --e2e active 600    # tight overlap budget: the cut has to drop rows
./run_tests.sh --e2e active        # default budget: the cut is satisfied by stubbing
./run_tests.sh --e2e dry_run       # requests untouched, shadow cuts logged

# C. The regression tests against 0.1.0. Expect: "17 failed, 2 passed".
~/Projects/ctx-hop/plugin-review/run_new_tests_on_original.sh
```

To see the 0.1.0 defects one by one, with printed evidence instead of assertions:

```bash
SITE=$(ls -dt ~/.hermes/installs/*/environments/*/venv/lib/python*/site-packages | head -1)
env -u HERMES_HOME PYTHONPATH=$HOME/.hermes/hermes-agent:$SITE HERMES_DISABLE_LAZY_INSTALLS=1 \
  ~/Projects/ctx-hop/.venv-test/bin/python ~/Projects/ctx-hop/plugin-review/probe_original.py
```

In run C, a failure shows the test is sensitive to the change. Some of those tests stop at the first assertion that names a 0.2.0 field, so the probe is the cleaner defect-by-defect evidence for 0.1.0.

## 4. The fact that 0.1.0 missed

Hermes builds each request from its stored rows and removes every persistence field from the copy before the engine sees it. `agent/turn_context.py:1510` pops `PERSISTENCE_ONLY_MESSAGE_FIELDS`, which includes `message_uid` and `_row_id`. `select_context()` then receives two lists:

- `request_messages`: what will be sent. No ids.
- `conversation_messages`: the stored rows. Ids included.

Hermes's own test states this: `tests/agent/test_context_engine_message_uid.py::test_a_select_context_selection_is_stripped_before_the_provider`.

0.1.0 looked for its cursor in `request_messages`. Its test passed because the fixture left ids on the request rows. Every 0.2.0 test builds the request by stripping with Hermes's own `PERSISTENCE_ONLY_MESSAGE_FIELDS` (`tests/conftest.py`, `Kit.request`).

## 5. Defects and fixes

"Probe" is a section of `probe_original.py` output (`evidence/probe-0.1.0.txt`). Tests are in `tests/test_engine_and_hermes_integration.py` unless a file is named.

| # | Defect in 0.1.0 | Evidence on 0.1.0 | Fix in 0.2.0 | Regression tests |
|---|---|---|---|---|
| 1 | The slide changed nothing: the cursor was searched for in rows that carry no ids | Probe 1: 161 rows in, 161 out, `slide_count=1 cursor_uid=None` | `frame.align_rows` matches request rows to stored rows; the cut is planned on the matched ids | `test_d1_*` (5 tests), `test_frame.py::test_alignment_*` |
| 2 | The header changed on every tool step, so the prompt cache lost its prefix at row 1 | Probe 2b: "40 oversized tool result(s) stubbed" then "41" | The header is rendered once at the cut and stored (`header_text`); it holds no live counts | `test_d2_d3_prefix_is_byte_stable_...` |
| 3 | Every tool result became a stub one call after it was read | Probe 2: result A verbatim on call N, a stub on call N+1 | A stored boundary separates the carried tail (stubbed) from live work (verbatim) | `test_d2_d3_...`, `test_d3_second_cut_...`, `test_frame.py::test_cut_made_mid_turn_...` |
| 4 | A fault outside one inner `try` sent the full transcript | Probe 3: "full request passed through: True" | `select_context` catches everything; the engine replays its last known frame or sends a bounded tail | `test_d4_*` (3 tests), `test_frame.py::test_emergency_tail_...` |
| 5 | The spike and truncation guards compared a request's size with itself | Probe 4: `prev_chars == chars`; a real +15,500-token call flagged as a spike; the drop after a slide flagged as truncation | The previous size is the request behind the last trusted reading; the current size is the request as sent | `test_d5_*` (4 tests) |
| 6 | `compress()` returned a header and stubs, which Hermes stores as the transcript | Probe 5: 162 rows returned, 40 of them stubs | `compress()` returns its input unchanged and arms a cut | `test_d6_compress_...` |
| 7 | Task was the session's first user message, kept forever; Continue was a row count | Probe 2: "Task: ask 0: ..." | Task is the newest user message that states a request; Continue is the model's newest text; both are taken at the cut | `test_d7_header_...`, `test_frame.py::test_task_is_the_last_real_request_...` |

### Found while fixing

| # | Defect in 0.1.0 | Fix in 0.2.0 | Test |
|---|---|---|---|
| 8 | A background-review fork is rebound with `session_id=""` (`agent/background_review.py:987`). 0.1.0 ignored an empty id, so the fork kept the parent's session and its usage and slides landed on the parent | An empty id detaches the engine: it reads the parent's frame and writes nothing | `test_a_detached_fork_reads_the_parent_frame_and_writes_nothing` |
| 9 | `/new` or `/reset` deleted the stored cursor of the session being left, which a later resume would need | `on_session_reset` clears in-memory counters only; `/hop reset` clears a stored frame | `test_session_reset_keeps_the_stored_frame` |
| 10 | The trigger read the window from stored state, which any engine clone (another model, a fork) could overwrite | The trigger uses the serving engine's own `context_length` | covered by the e2e window check |
| 11 | `/hop` resolved its store from `$HERMES_HOME`. One gateway serves every profile, so a command in a hop64 chat could act on the default profile's store | Home resolution asks Hermes's `get_hermes_home()` first; `/hop` then looks for the session in sibling profile stores | `test_home_resolution_follows_the_profile_hermes_has_bound` |
| 12 | `install.sh` enabled the plugin only when a `plugins.enabled` list already existed; without it Hermes loads the engine and leaves `/hop` unregistered | The installer creates the list | `test_install_sh_...`, `test_hop_command_is_registered_by_hermes_once_the_plugin_is_enabled` |
| 13 | In a dry run the shadow frame was re-cut on every call above 80%, because billed tokens never fall when the request is left alone | Billed tokens are scaled by the shadow frame's share of the request, so shadow cuts come at the rate active mode would take them | `test_dry_run_leaves_requests_alone_and_cuts_the_shadow_frame_once`, e2e dry run |
| 14 | `hop_fetch` read active rows only | It reads `TranscriptView.ALL`, so a stub still resolves after a compaction archives its row | read by inspection; see section 8 |

## 6. How 0.2.0 works

Five stored values per session describe a frame: `cursor_uid`/`cursor_row_id`, `boundary_uid`/`boundary_row_id` and `header_text`. A second set prefixed `shadow_` holds the dry-run frame.

**Each provider call, `select_context()` (`engine.py:404`, `_select` at `:433`):**

1. With no cursor and no cut due, return `None`. The request goes out as Hermes built it. No store write.
2. Align request rows to stored rows (`frame.align_rows`, `frame.py:133`). The walk runs newest to oldest and compares role and tool-call ids. Prefill rows stay unmapped and are always kept. Stored rows Hermes dropped from the replay (an interrupted read-only tool block) are skipped.
3. Locate the cursor by uid, then by row order (`locate_cursor`). Row order covers the case where the gateway loaded only the newest rows. A cursor that cannot be placed at all causes a new cut (`slide_reason: cursor_lost`).
4. If a cut is due, plan it (`plan_slide`, `frame.py:286`), render the header (`render_header`) and store cursor, boundary and header in one write.
5. Build the request (`build_frame`): system rows, prefill rows, header, then every row from the cursor on. Rows up to the boundary pass through `stub_for`; rows after it are the dicts Hermes built, untouched.

**After each response, `update_from_response()` (`engine.py:305`, `_record_usage` at `:329`):** record billed prompt tokens, run the two guards, and set `pending_slide` when the peak is strictly above 80% of the window.

**Why the prefix is stable.** Between two cuts, the header is a stored string, a carried-tail row is either its own bytes or a stub computed from its own content and uid, and a live row is never altered. New rows arrive only at the end.

**Faults (`_select_failed`, `engine.py:628`).** When the store cannot be read, the last state this process read is used. When nothing usable exists and the session was cut before, or the request measures above the threshold, `emergency_tail` sends the system rows plus the newest whole groups inside the overlap budget. In dry run the request is always returned unchanged.

**Forks (`_select_detached`, `engine.py:562`).** A detached engine applies its parent's frame read-only. If it cannot, and its request measures above the threshold, it sends the bounded tail.

## 7. End-to-end evidence

`tests/e2e_wire.py` builds a scratch home, starts an HTTP server on a free local port, and runs a real `AIAgent` (`run_agent.AIAgent`) with the profile's real persistence store and the real `read_file` tool. The server records each request body and answers from a script. It bills one token per four characters of the messages it received, so the 80% trigger follows the real wire size. The fourth turn is run by a second `AIAgent` whose history is loaded from the store the way the gateway loads it (`gateway/session_transcript.py:667`).

From `evidence/e2e-active-600.txt` (window 65,536, threshold 52,428):

| Request | Messages | Tokens billed | Note |
|---|---|---|---|
| 14 | 30 | 55,611 | first response above 80% |
| 15 | 8 | 5,747 | cut #1: 25 rows dropped, 2 results stubbed |
| 30 | 38 | 55,180 | above 80% again |
| 31 | 8 | 5,741 | cut #2: 57 rows before the frame |

- 42 requests, largest 84.9% of the window.
- 25 pairs of consecutive requests inside one frame; the later request extended the earlier one byte for byte in all 25.
- The new agent's first request carried the same header and extended the last request of the first agent.
- `hop_fetch`, called by the scripted model with a uid copied from a stub, returned the original `read_file` result from disk.
- On disk afterwards: 84 rows, all with a `message_uid`, all 37 tool results in full, no header or stub rows.
- Header #1 Task was the first turn's request although the live user message was "continue". Header #2 Task was the request live at the second cut.
- `frames.jsonl`: every `frame` event matched every request row (`unmapped: 0`); no `select_error`; no usage reading flagged.

With the default budget (`evidence/e2e-active.txt`) both cuts were satisfied by stubbing alone: 0 rows dropped, 13 then 26 stubs, 55,606 to 7,177 tokens at the first cut, largest request 86.4%.

In dry run (`evidence/e2e-dry_run.txt`) no header or stub reached the wire, and two shadow cuts were logged with estimated frames of 6,936 and 8,415 tokens against 6,922 and 8,498 in the active run. The scripted endpoint accepts any size, so requests grew to 231.8% of the window; a real provider would have refused long before.

## 8. What this does not establish

- **No live gateway run.** Nothing ran on Desktop, Discord, a Bot Chat, or against Ollama on hop64. The end-to-end script uses a bare `AIAgent` with the profile store, not the gateway runner, and a scripted endpoint, not a model.
- **Provider cache hits were not measured.** The evidence is that the request bytes keep their prefix.
- **The largest request is above 80% by design.** The trigger reads the response, so the request that crosses the line has already been sent. A single step that adds more than 20% of the window overflows before any cut. On a 65,536 window that is about 13,000 tokens.
- **A switch to a smaller window is not handled.** After a fallback from a 1M model to hop64, the existing frame can exceed the new window on the first request.
- **A real review fork was not run.** The detach path was driven through the engine's API. Which session id a fork's engine holds before Hermes detaches it was read from `agent/background_review.py`, not observed.
- **`/hop` dispatch on a live surface was not exercised.** Registration was checked through Hermes's `discover_plugins`.
- **The Desktop pane was not rendered.** `desktop/plugin.js` is unchanged and does not show the new boundary and header fields. The dashboard routes were tested with FastAPI's test client.
- **The 5,000-row gateway bound** was tested with synthetic rows, not a real 5,000-row session.
- **`hop_fetch` reading archived rows** (item 14) is by inspection of `TranscriptView`. No test archives a row and fetches it.
- **State writes are whole-row.** A `/hop` command and an engine write within the same few milliseconds can overwrite each other.
- **`hop_fetch` reads the whole transcript per call.** Cost grows with session length.
- **`install.sh --apply-config` rewrites `config.yaml` through a YAML dump.** Comments and key order are lost; a timestamped backup is written first. This behaviour is unchanged from 0.1.0.
- **The desktop's rewrite of `/new` to a compress inside a Bot Chat** is taken from the ctx-hop skill notes for an earlier checkout. On v1.0.0 only the manual compress path was checked: `gateway.session_mutation_compress._engine_compress` reports no change for this engine.

## 9. Checks worth making independently

A verifier who distrusts this report can go straight to these.

1. Confirm the stripping: read `agent/turn_context.py:1499-1511` and `agent/turn_request_assembly.py:168-175`.
2. Confirm the end-to-end script measures the wire: read `Handler.do_POST` in `tests/e2e_wire.py`. `WIRE` holds the request bodies the HTTP server received.
3. Try to break prefix stability. `./run_tests.sh --e2e active 600` writes `wire-active-overlap600.json` to the scratch directory it prints; compare any two consecutive requests that share a header.
4. Try shapes the tests do not cover: multimodal content lists, a tool result exactly at the 500-token threshold, a session whose first rows have no `message_uid`, MoA context appended to the request.
5. Check the estimator. Budgets and stub thresholds use four characters per token (`metrics.py`). A tokenizer that yields more tokens per character makes the carried tail larger than its budget suggests.
6. Read `engine.py:_select_failed` and decide whether the bounded tail is the right answer for each path into it.

## 10. Decisions waiting on Mark

1. **Spec.** The 2026-12-03 lock says the conversation moves to a fresh session at 80%. This plugin keeps one session and moves the frame, so `@session:<profile>/<id>` points at the session the model is already in.
2. **Smaller-window fallback.** The locked design refuses a fallback whose window is smaller than the last prompt. A context engine can only replace a request, so the choice here is between cutting early on an estimate and leaving it.
3. **The hop64 dry run.** It needs `install.sh --profile hop64 --apply-config --mode dry_run` and a gateway restart. Neither has been done.
