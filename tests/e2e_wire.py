"""End-to-end check of the plugin inside a real Hermes AIAgent turn loop.

Nothing here touches the live Hermes home. A scratch HERMES_HOME is built under the directory given as
argv[1]; the model endpoint is a local HTTP server started by this script on a free port. That server
records every request body it receives (what Hermes actually put on the wire) and answers from a
script: read a file with the real ``read_file`` tool, or reply with text. Its ``usage.prompt_tokens``
is the size of the request it was sent, so the engine's 80% trigger is driven by the real wire size.

Run:  python e2e_wire.py <scratch-dir> [active|dry_run] [overlap_max_tokens]

A small ``overlap_max_tokens`` (for example 2000) forces a cut that has to drop rows, not only stub them.
The last turn is run by a second AIAgent built from the stored transcript, the way a restarted gateway
resumes a session, to show the frame survives a new process.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
HERMES_ROOT = Path(os.environ.get("HERMES_AGENT_ROOT") or (Path.home() / ".hermes" / "hermes-agent"))
WINDOW = 65_536
MODEL = "slide-e2e"

WIRE: list[dict] = []          # every chat request with tools, in order
AUX: list[dict] = []           # any other request (titles and the like)
SCRIPT: list[tuple] = []       # pending model actions
LOCK = threading.Lock()


def wire_tokens(body: dict) -> int:
    """What the fake provider bills: 1 token per 4 characters of the messages it received."""
    return len(json.dumps(body.get("messages", []), ensure_ascii=False)) // 4


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _send(self, code: int, payload: dict | str, content_type: str = "application/json") -> None:
        data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send(200, {"object": "list", "data": [{"id": MODEL, "object": "model", "context_length": WINDOW}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if not self.path.endswith("/chat/completions"):
            return self._send(404, {"error": {"message": f"no route {self.path}"}})
        prompt_tokens = wire_tokens(body)
        with LOCK:
            if body.get("tools"):
                WIRE.append(body)
                action = SCRIPT.pop(0) if SCRIPT else ("text", "script exhausted")
            else:
                AUX.append(body)
                action = ("text", "ok")
        n = len(WIRE)
        if action[0] == "fetch_first_stub":
            match = re.search(r'slide_fetch\(session_id=\\?"([^"\\]+)\\?", message_uid=\\?"([0-9a-f]{32})', json.dumps(body["messages"]))
            if match:
                action = ("tool", "slide_fetch", {"session_id": match.group(1), "message_uid": match.group(2)})
            else:
                action = ("text", "NO STUB FOUND IN REQUEST")
        if action[0] == "fetch_header_uid":
            # A row behind the cursor: its message_uid is named only in the frame header.
            blob = json.dumps(body["messages"])
            sid = re.search(r'slide_fetch\(session_id=\\?"([^"\\]+)', blob)
            uid = re.search(r'- read_file: message_uid=\\?"([0-9a-f]{32})', blob)
            if sid and uid:
                action = ("tool", "slide_fetch", {"session_id": sid.group(1), "message_uid": uid.group(1), "offset": 0})
            else:
                action = ("text", "NO HEADER UID FOUND IN REQUEST")
        if action[0] == "fetch_next_page":
            pages = [json.loads(text_of(m)) for m in body["messages"]
                     if m.get("role") == "tool" and '"next_offset"' in text_of(m)]
            row = next((r for r in pages[-1]["rows"] if r["is_target"]), None) if pages else None
            if row and row.get("next_offset"):
                action = ("tool", "slide_fetch", {"session_id": pages[-1]["session_id"],
                                                "message_uid": row["message_uid"], "offset": row["next_offset"]})
            else:
                action = ("text", "NO NEXT PAGE FOUND IN REQUEST")
        if action[0] == "tool":
            message = {"role": "assistant", "content": None, "tool_calls": [{
                "id": f"call_{n:04d}", "type": "function",
                "function": {"name": action[1], "arguments": json.dumps(action[2])}}]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": action[1]}
            finish = "stop"
        usage = {"prompt_tokens": prompt_tokens, "completion_tokens": 20, "total_tokens": prompt_tokens + 20}
        if body.get("stream"):
            delta = dict(message)
            if delta.get("tool_calls"):
                delta["tool_calls"] = [{**tc, "index": i} for i, tc in enumerate(delta["tool_calls"])]
            chunks = [
                {"id": f"c{n}", "object": "chat.completion.chunk", "model": MODEL,
                 "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"id": f"c{n}", "object": "chat.completion.chunk", "model": MODEL,
                 "choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
                {"id": f"c{n}", "object": "chat.completion.chunk", "model": MODEL, "choices": [], "usage": usage},
            ]
            payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return self._send(200, payload, "text/event-stream")
        self._send(200, {"id": f"c{n}", "object": "chat.completion", "model": MODEL,
                         "choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})


def text_of(msg: dict) -> str:
    content = msg.get("content")
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False) if content is not None else ""


def main() -> int:
    scratch = Path(sys.argv[1]).resolve()
    mode = sys.argv[2] if len(sys.argv) > 2 else "active"
    overlap = int(sys.argv[3]) if len(sys.argv) > 3 else None
    label = mode if overlap is None else f"{mode}-overlap{overlap}"
    home = scratch / f"home-{label}"
    files = scratch / "files"
    (home / "plugins").mkdir(parents=True, exist_ok=True)
    files.mkdir(parents=True, exist_ok=True)
    link = home / "plugins" / "local-attention-layer"
    if not link.exists():
        link.symlink_to(PLUGIN)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{port}/v1"

    (home / "config.yaml").write_text(
        "model:\n"
        f"  default: {MODEL}\n  provider: custom\n  base_url: {base_url}\n  context_length: {WINDOW}\n"
        "context:\n  engine: local-attention-layer\n"
        "compression:\n  enabled: false\n"
        f"local_attention_layer:\n  mode: {mode}\n" + (f"  overlap_max_tokens: {overlap}\n" if overlap else "") +
        "memory:\n  memory_enabled: false\n  user_profile_enabled: false\n",
        encoding="utf-8",
    )
    os.environ["HERMES_HOME"] = str(home)
    os.environ["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
    os.environ.setdefault("OPENAI_API_KEY", "e2e")
    sys.path.insert(0, str(HERMES_ROOT))

    # 40 files of ~16,000 characters: each read costs the scripted provider ~4,200 tokens.
    paths = []
    for i in range(40):
        p = files / f"doc_{i:02d}.txt"
        p.write_text("".join(f"doc {i:02d} line {j:04d} MARK-{i:02d}-{j:04d} lorem ipsum dolor sit amet\n" for j in range(260)))
        paths.append(str(p))

    from persistence_assembly import open_persistence, profile_scope
    from run_agent import AIAgent

    # The gateway hands every agent the profile's store; without one a bare AIAgent keeps its rows in
    # memory only and they never get a message_uid. "context_engine" is the toolset that gates the
    # engine's own tools (agent/agent_init.py _inject_context_engine_tools).
    session_id = f"e2e-{label}"
    live_store = open_persistence(profile_scope(home=home))
    def new_agent():
        return AIAgent(
            model=MODEL, provider="custom", base_url=base_url, api_key="e2e",
            enabled_toolsets=["file", "context_engine"], quiet_mode=True, platform="cli",
            skip_memory=True, skip_context_files=True, max_iterations=40, session_id=session_id,
            persistence=live_store,
        )

    SELECT_RETURNS: list[bool] = []   # one per select_context() call: True when it returned None

    def record_select(eng):
        inner = eng.select_context
        def wrapped(request_messages, **kwargs):
            out = inner(request_messages, **kwargs)
            SELECT_RETURNS.append(out is None)
            return out
        eng.select_context = wrapped

    agent = new_agent()
    engine = agent.context_compressor
    record_select(engine)
    checks: list[tuple[str, bool]] = []

    def check(name: str, ok: bool) -> None:
        checks.append((name, bool(ok)))

    print(f"engine={getattr(engine, 'name', type(engine).__name__)} context_length={engine.context_length} "
          f"threshold_tokens={engine.threshold_tokens} compression_enabled={agent.compression_enabled}")
    tools = [t["function"]["name"] for t in agent.tools]
    print(f"slide_fetch registered as a tool: {'slide_fetch' in tools}")
    check("Hermes loaded the local-attention-layer engine with compression disabled",
          getattr(engine, "name", "") == "local-attention-layer" and agent.compression_enabled is False)
    check("the engine reads the configured window", engine.context_length == WINDOW)
    check("slide_fetch is registered as a tool", "slide_fetch" in tools)

    def read(i):
        return ("tool", "read_file", {"path": paths[i]})

    turns = [
        ("Read the docs in the files directory one at a time and tell me which MARK ids you saw.",
         [read(i) for i in range(0, 7)] + [("text", "Saw MARK ids for docs 00-06.")]),
        ("continue",
         [read(i) for i in range(7, 20)] + [("text", "Saw MARK ids for docs 07-19.")]),
        ("Now quote the first line of an earlier doc exactly.",
         [("fetch_header_uid",), ("fetch_next_page",), ("text", "Quoted from the fetched row.")]),
    ]
    restart_turn = ("Read two more docs and report.", [read(20), read(21), ("text", "Saw MARK ids for docs 20-21.")])
    second_cut_turn = ("Keep going through the remaining docs and list their MARK ids.",
                       [read(i) for i in range(22, 36)] + [("text", "Saw MARK ids for docs 22-35.")])

    history = None
    turn_first_wire = []
    for user_text, actions in turns:
        with LOCK:
            SCRIPT.clear()
            SCRIPT.extend(actions)
            turn_first_wire.append(len(WIRE))
        result = agent.run_conversation(user_text, conversation_history=history)
        history = result.get("messages")
        print(f"turn done: api_calls={result.get('api_calls')} failed={result.get('failed')} "
              f"final={str(result.get('final_response'))[:60]!r} stored_rows={len(history or [])}")

    # A new agent, a new engine instance, history loaded from the store as the gateway loads it
    # (gateway/session_transcript.py): the restart case.
    restart_wire_start = len(WIRE)
    agent2 = new_agent()
    record_select(agent2.context_compressor)
    reloaded = [m.as_openai_message() for m in live_store.messages.read_conversation(session_id)]
    with LOCK:
        SCRIPT.clear()
        SCRIPT.extend(restart_turn[1])
        turn_first_wire.append(len(WIRE))
    result = agent2.run_conversation(restart_turn[0], conversation_history=reloaded)
    print(f"restart turn done: api_calls={result.get('api_calls')} failed={result.get('failed')} "
          f"final={str(result.get('final_response'))[:60]!r} reloaded_rows={len(reloaded)} "
          f"reloaded_rows_with_uid={sum(1 for m in reloaded if m.get('message_uid'))}")

    # Enough further work to pass 80% a second time: the second cut.
    with LOCK:
        SCRIPT.clear()
        SCRIPT.extend(second_cut_turn[1])
        turn_first_wire.append(len(WIRE))
    result = agent2.run_conversation(second_cut_turn[0], conversation_history=result.get("messages"))
    print(f"second-cut turn done: api_calls={result.get('api_calls')} failed={result.get('failed')} "
          f"final={str(result.get('final_response'))[:60]!r}")
    server.shutdown()

    # ---------------------------------------------------------------- what went over the wire
    print(f"\nrequests on the wire: {len(WIRE)} (other requests: {len(AUX)})")
    header_idx = lambda msgs: next((i for i, m in enumerate(msgs) if text_of(m).startswith("[slide frame")), None)
    rows = []
    for n, body in enumerate(WIRE):
        msgs = body["messages"]
        stubs = sum(1 for m in msgs if m.get("role") == "tool" and text_of(m).startswith("[slide stub:"))
        rows.append((n, len(msgs), wire_tokens(body), header_idx(msgs), stubs))
    print(" req  msgs  tokens  header_at  stubs")
    for n, count, tokens, hidx, stubs in rows:
        mark = "  <- first request of a turn" if n in turn_first_wire else ""
        print(f" {n:3d}  {count:4d}  {tokens:6d}  {str(hidx):>9}  {stubs:5d}{mark}")

    framed = [n for n, _c, _t, hidx, _s in rows if hidx is not None]
    peak = max(t for _n, _c, t, _h, _s in rows)
    print(f"\nlargest request: {peak} tokens of a {WINDOW} window ({peak / WINDOW:.1%})")
    print(f"requests carrying a frame header: {len(framed)} (first at request {framed[0] if framed else None})")

    # Prefix stability: between two cuts each request must extend the previous one byte for byte.
    breaks, checked = [], 0
    for a, b in zip(framed, framed[1:]):
        if b != a + 1:
            continue
        prev, cur = WIRE[a]["messages"], WIRE[b]["messages"]
        same_frame = text_of(prev[header_idx(prev)]) == text_of(cur[header_idx(cur)])
        if not same_frame:
            continue  # a new cut: the prefix is expected to change here
        checked += 1
        if cur[: len(prev)] != prev:
            first = next(i for i, (x, y) in enumerate(zip(prev, cur)) if x != y)
            breaks.append((a, b, first))
    print(f"consecutive requests inside one frame: {checked}; prefix changed in: {len(breaks)} {breaks[:5]}")
    same_header = extends = None

    headers = []
    for n in framed:
        h = text_of(WIRE[n]["messages"][header_idx(WIRE[n]["messages"])])
        if not headers or headers[-1][1] != h:
            headers.append((n, h))
    if framed and restart_wire_start < len(WIRE) and restart_wire_start - 1 in framed:
        prev, cur = WIRE[restart_wire_start - 1]["messages"], WIRE[restart_wire_start]["messages"]
        hp, hc = header_idx(prev), header_idx(cur)
        same_header = hc is not None and text_of(prev[hp]) == text_of(cur[hc])
        extends = cur[: len(prev)] == prev
        print(f"restart: first request of the new agent has the same header: {same_header}; "
              f"extends the last pre-restart request byte for byte: {extends}")
    print(f"distinct frame headers (= cuts): {len(headers)}")
    for n, h in headers:
        print(f"--- header first seen at request {n}\n{h}")

    if framed:
        first = WIRE[framed[0]]["messages"]
        before = WIRE[framed[0] - 1]["messages"]
        hidx = header_idx(first)
        print(f"\nat the first cut: {len(before)} msgs -> {len(first)} msgs; "
              f"{wire_tokens(WIRE[framed[0] - 1])} -> {wire_tokens(WIRE[framed[0]])} tokens")
        print("roles after the header:", [m.get("role") for m in first[hidx + 1: hidx + 7]], "...")
        last_tool = [m for m in first if m.get("role") == "tool"][-1]
        print("newest tool result at the cut is verbatim:", not text_of(last_tool).startswith("[slide stub:"),
              f"({len(text_of(last_tool))} chars)")

    fetched_ok = False
    # slide_fetch through the real tool path and the real store.
    fetch_results = [m for body in WIRE for m in body["messages"]
                     if m.get("role") == "tool" and '"matched_index"' in text_of(m)]
    if fetch_results:
        payload = json.loads(text_of(fetch_results[-1]))
        row = next(r for r in payload["rows"] if r["is_target"])
        fetched_ok = bool(payload["success"]) and row["role"] == "tool" and "MARK-" in row["content"]
        print(f"\nslide_fetch returned success={payload['success']} role={row['role']} tool={row['tool_name']} "
              f"chars={len(row['content'])} contains_MARK={'MARK-' in row['content']}")
    else:
        print("\nslide_fetch result not seen on the wire")

    # The transcript on disk must still hold every tool result in full.
    from persistence.conversation.messages import TranscriptRead

    store = live_store
    stored_rows: list[tuple] = []
    try:
        stored = store.messages.read_transcript(session_id, TranscriptRead())
        tool_rows = [r for r in stored if r.role == "tool"]
        full = sum(1 for r in tool_rows if "MARK-" in text_of({"content": r.content}))
        stub_rows = sum(1 for r in stored if text_of({"content": r.content}).startswith("[slide"))
        print(f"\ntranscript on disk: {len(stored)} rows, {len(tool_rows)} tool rows, "
              f"{full} read_file results stored in full, rows starting with '[slide': {stub_rows}, "
              f"rows with a message_uid: {sum(1 for r in stored if r.message_uid)}")
        read_rows = [r for r in tool_rows if r.tool_name == "read_file"]
        check("every read_file result is stored in full on disk", bool(read_rows) and full >= len(read_rows))
        check("no header or stub was written to the transcript", stub_rows == 0)
        check("every stored row has a message_uid", all(r.message_uid for r in stored))
        stored_rows = [(r.role, r.message_uid, text_of({"content": r.content})) for r in stored]
    finally:
        store.close()

    log = home / "local-attention-layer" / "frames.jsonl"
    events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    kinds: dict[str, int] = {}
    for e in events:
        kinds[e["event"]] = kinds.get(e["event"], 0) + 1
    print(f"frames.jsonl events: {kinds}")
    for e in events:
        if e["event"] == "frame" and e.get("did_slide"):
            print("  slide:", {k: e[k] for k in ("mode", "slide_reason", "slide_count", "full_msg_count", "frame_msg_count",
                                                "dropped_msg_count", "stubbed_tool_count", "est_full_tokens",
                                                "est_frame_tokens", "align")})
        if e["event"] in ("select_error", "usage_error"):
            print("  ERROR:", e)
    flagged = [e for e in events if e["event"] == "usage" and (e.get("truncation_reason") or not e.get("trusted"))]
    print(f"usage readings flagged as spike or truncation: {len(flagged)}")
    json.dump(WIRE, open(scratch / f"wire-{label}.json", "w"))

    slides = [e for e in events if e["event"] == "frame" and e.get("did_slide")]
    errors = [e for e in events if e["event"] in ("select_error", "usage_error")]

    # ---------------------------------------------------------------- the cut, call by call
    import hashlib
    sha = lambda text: hashlib.sha256(text.encode()).hexdigest()[:16]
    uid_re = re.compile(r"\b[0-9a-f]{32}\b")
    usages = [e for e in events if e["event"] == "usage"]   # one per provider call, in wire order
    print(f"\nselect_context() calls: {len(SELECT_RETURNS)}; returned None: {sum(SELECT_RETURNS)}; "
          f"returned a frame: {len(SELECT_RETURNS) - sum(SELECT_RETURNS)}")
    for e in slides:
        print(f"CUT #{e['slide_count']} mode={e['mode']} cursor_row_id={e['cursor_row_id']} cursor_uid={e['cursor_uid']} "
              f"boundary_row_id={e['boundary_row_id']} dropped={e['dropped_msg_count']} stubbed={e['stubbed_tool_count']} "
              f"header_sha256={e['header_sha256']}")
    over = next((i for i, e in enumerate(usages) if e["decision"] == "over"), None)
    if over is not None and over + 2 < len(WIRE):
        for i in (over - 1, over, over + 1, over + 2):
            msgs = WIRE[i]["messages"]
            h = header_idx(msgs)
            print(f"  call {i}: billed prompt_tokens={usages[i]['prompt_tokens']} "
                  f"({usages[i]['prompt_tokens'] * 5} vs {WINDOW * 4}) decision={usages[i]['decision']} "
                  f"msgs={len(msgs)} header_sha256={sha(text_of(msgs[h])) if h is not None else None}")
    check("select_context() ran once per provider call", len(SELECT_RETURNS) == len(WIRE))
    order = {u: i for i, (_r, u, _c) in enumerate(stored_rows)}
    cursor_at = [order.get(e["cursor_uid"]) for e in slides]
    print(f"cursor position in the stored transcript at each cut: {cursor_at} of {len(stored_rows)} rows")
    check("the cursor never moved backward",
          all(c is not None for c in cursor_at) and cursor_at == sorted(cursor_at))

    if mode == "active" and over is not None and slides:
        cut, after = WIRE[over + 1]["messages"], WIRE[over + 2]["messages"]
        check("the call that crossed 80% went out on the old window, with no header",
              header_idx(WIRE[over]["messages"]) is None and usages[over]["prompt_tokens"] * 5 > WINDOW * 4
              and usages[over - 1]["prompt_tokens"] * 5 <= WINDOW * 4)
        check("the very next request is the frame, and it is billed under 80%",
              header_idx(cut) == 1 and usages[over + 1]["prompt_tokens"] * 5 <= WINDOW * 4)
        check("the header on the wire is the one logged at the cut",
              sha(text_of(cut[1])) == slides[0]["header_sha256"])
        check("the header hash is unchanged on the call after the cut",
              header_idx(after) == 1 and sha(text_of(after[1])) == sha(text_of(cut[1])))

        # uids: in the header (and the stubs), never in the user's own text
        header_uids = set(uid_re.findall(text_of(cut[1])))
        user_text_uids = [u for body in WIRE for m in body["messages"]
                          if m.get("role") == "user" and not text_of(m).startswith("[slide frame")
                          for u in uid_re.findall(text_of(m))]
        dropped_uids = {d["message_uid"] for d in slides[0].get("dropped_tools", [])}
        print(f"\nmessage_uids in the header at cut #1: {sorted(header_uids)}; "
              f"message_uids in user-typed messages across all {len(WIRE)} requests: {len(user_text_uids)}")
        check("the header names the message_uid of every dropped tool result", bool(dropped_uids) and dropped_uids <= header_uids)
        check("no user-typed message on the wire carries a message_uid", not user_text_uids)

        # paging: the dropped row, read by message_uid at offset 0 and then at next_offset
        fetch_events = [e for e in events if e["event"] == "slide_fetch"]
        for e in fetch_events:
            print(f"  slide_fetch message_uid={e['message_uid']} offset={e['offset']} returned_chars={e['returned_chars']} "
                  f"total_chars={e['total_chars']} truncated={e['truncated']} next_offset={e['next_offset']}")
        pages = {}
        for body in WIRE:
            for m in body["messages"]:
                if m.get("role") == "tool" and '"matched_index"' in text_of(m):
                    payload = json.loads(text_of(m))
                    row = next(r for r in payload["rows"] if r["is_target"])
                    if row["message_uid"] in dropped_uids:
                        pages[row["offset"]] = row["content"].split("\n...[truncated at offset")[0]
        on_disk = next((c for _r, u, c in stored_rows if u in dropped_uids and pages), "")
        joined = "".join(pages[k] for k in sorted(pages))
        print(f"  dropped row read back in {len(pages)} page(s) at offsets {sorted(pages)}: {len(joined)} chars; "
              f"on disk: {len(on_disk)} chars; identical: {joined == on_disk and bool(joined)}")
        check("slide_fetch paged a dropped row by message_uid and the pages equal the row on disk",
              len(pages) == 2 and joined == on_disk and bool(joined))
        check("active mode returned a frame on every call from the cut on",
              not any(SELECT_RETURNS[over + 1:]) and all(SELECT_RETURNS[: over + 1]))
    elif mode != "active":
        check("dry run: select_context() returned None on every call", bool(SELECT_RETURNS) and all(SELECT_RETURNS))
        if over is not None and over + 1 < len(WIRE):
            sent = [m for m in WIRE[over + 1]["messages"] if m.get("role") != "system"]
            same = [(m.get("role"), text_of(m)) == (r, c) for m, (r, _u, c) in zip(sent, stored_rows)
                    if m.get("role") in ("user", "tool")]
            roles_same = [m.get("role") for m in sent] == [r for r, _u, _c in stored_rows[: len(sent)]]
            print(f"  request after the shadow cut: {len(sent)} rows; roles match the transcript: {roles_same}; "
                  f"user and tool rows byte-identical to the transcript: {sum(same)}/{len(same)}")
            check("dry run: the request after the shadow cut is the full stored transcript, unchanged",
                  roles_same and bool(same) and all(same))
    check("no engine fault was logged", not errors)
    check("no usage reading was flagged as a spike or a truncation", not flagged)
    check("every frame event matched every request row to a stored row",
          all(e["align"]["unmapped"] == 0 for e in events if e["event"] == "frame"))
    if mode == "active":
        first = framed[0] if framed else None
        check("two cuts happened, numbered #1 and #2",
              len(slides) == 2 and len(headers) == 2 and "frame #1 " in headers[0][1] and "frame #2 " in headers[1][1])
        second = headers[1][0] if len(headers) > 1 else None
        check("the second cut also shrank the request, by dropping more rows or stubbing more results",
              second is not None and rows[second][2] < rows[second - 1][2] / 2 and len(slides) == 2
              and (slides[1]["dropped_msg_count"] > slides[0]["dropped_msg_count"]
                   or slides[1]["stubbed_tool_count"] > slides[0]["stubbed_tool_count"]))
        check("the second cut names the request that was live when it was taken",
              len(headers) > 1 and "Task: Keep going through the remaining docs" in headers[1][1])
        check("the cut was taken on the first request after usage passed 80%",
              first is not None and rows[first - 1][2] > WINDOW * 4 // 5 and rows[first - 2][2] <= WINDOW * 4 // 5)
        check("the request shrank at the cut", first is not None and rows[first][2] < rows[first - 1][2] / 2)
        check("no request exceeded the window", peak <= WINDOW)
        check("requests inside one frame only grew at the end", checked > 0 and not breaks)
        frame_of = {}
        for n in framed:
            frame_of.setdefault(text_of(WIRE[n]["messages"][header_idx(WIRE[n]["messages"])]), set()).add(rows[n][4])
        check("inside each frame no tool result turned into a stub after the cut",
              bool(frame_of) and all(len(counts) == 1 for counts in frame_of.values()))
        check("the frame survived a new agent on the stored session", same_header is True and extends is True)
        check("slide_fetch returned the original tool result from disk", fetched_ok)
        check("the header names the last real request, not 'continue'",
              bool(headers) and "Task: Read the docs in the files directory" in headers[0][1])
        check("the header says where the model left off",
              bool(headers) and "Continue: Saw MARK ids for docs 00-06." in headers[0][1])
        if overlap is not None and overlap <= 600:
            check("a tight overlap budget dropped rows, not only stubbed them",
                  bool(slides) and slides[0]["dropped_msg_count"] > 0)
    else:
        check("dry run sent no header and no stub", not framed and all(r[4] == 0 for r in rows))
        check("dry run sent every request as Hermes built it (each extends the previous turn's rows)",
              all(rows[i][1] > rows[i - 1][1] for i in range(1, len(rows))))
        check("dry run logged two shadow cuts, the number active mode takes on this script",
              len(slides) == 2 and all(e["mode"] == "dry_run" for e in slides))
        check("each shadow cut would have shrunk the request by more than half",
              all(e["est_frame_tokens"] < e["est_full_tokens"] / 2 for e in slides))
        check("dry run left the live frame empty",
              all(e.get("mode") == "dry_run" for e in events if e["event"] == "frame"))

    print()
    for name, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    failed = [name for name, ok in checks if not ok]
    print(f"\n{'ALL CHECKS PASSED' if not failed else 'CHECKS FAILED'} ({len(checks) - len(failed)}/{len(checks)})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
