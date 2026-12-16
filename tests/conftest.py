"""Pytest configuration: expose the Hermes checkout, load the plugin as a package, and provide the test kit.

Every engine call in these tests goes through Hermes's own ``_apply_context_engine_selection`` with a
request shaped the way Hermes builds one: the persistence fields are stripped from the request rows
(``agent/turn_context.py`` does this to every outgoing copy) and only the stored rows keep their ids.
A fixture that leaves ids on the request rows proves nothing about the live path.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest

os.environ.setdefault("HERMES_DISABLE_LAZY_INSTALLS", "1")

REPO_ROOT = Path(__file__).resolve().parent.parent
HERMES_ROOT = Path(os.environ.get("HERMES_AGENT_ROOT") or (Path.home() / ".hermes" / "hermes-agent"))

if str(HERMES_ROOT) not in sys.path:
    sys.path.insert(0, str(HERMES_ROOT))

if "local_attention_layer" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "local_attention_layer",
        REPO_ROOT / "__init__.py",
        submodule_search_locations=[str(REPO_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    pkg = importlib.util.module_from_spec(spec)
    sys.modules["local_attention_layer"] = pkg
    spec.loader.exec_module(pkg)


def uid(n: int) -> str:
    return f"{n:032x}"


class Kit:
    """Builders for stored histories, Hermes-shaped requests and engines in a scratch Hermes home."""

    SYSTEM = {"role": "system", "content": "System prompt"}

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.home = tmp_path / "home"
        self.log = logging.getLogger("local-attention-layer-test")
        self._next = 0

    uid = staticmethod(uid)

    # ---- stored rows (what Hermes holds: ids included) -------------------------------------------

    def row(self, role: str, content: str, **extra: Any) -> dict[str, Any]:
        self._next += 1
        return {"role": role, "content": content, **extra, "message_uid": uid(self._next), "_row_id": self._next}

    def tool_step(self, tag: str, tool_chars: int = 6000) -> list[dict[str, Any]]:
        """An assistant tool call and its result (the result is ~tool_chars/4 estimated tokens)."""
        call_id = f"call_{tag}"
        return [
            self.row("assistant", "", tool_calls=[
                {"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]),
            self.row("tool", f"result {tag}: " + "x" * tool_chars, tool_call_id=call_id, name="read_file"),
        ]

    def turn(self, tag: str, tool_chars: int = 6000) -> list[dict[str, Any]]:
        return [
            self.row("user", f"ask {tag}: please look into item {tag} " + "q " * 150),
            *self.tool_step(tag, tool_chars),
            self.row("assistant", f"answer {tag}: " + "a " * 150),
        ]

    def history(self, turns: int, tool_chars: int = 6000) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for i in range(turns):
            rows.extend(self.turn(str(i), tool_chars))
        return rows

    # ---- the request as Hermes sends it -----------------------------------------------------------

    def request(self, stored: list[dict[str, Any]], prefill: tuple[dict[str, Any], ...] = ()) -> list[dict[str, Any]]:
        from agent.message_metadata import PERSISTENCE_ONLY_MESSAGE_FIELDS

        body = [{k: v for k, v in m.items() if k not in PERSISTENCE_ONLY_MESSAGE_FIELDS} for m in stored]
        assert not any("message_uid" in m or "_row_id" in m for m in body)
        return [dict(self.SYSTEM), *[dict(p) for p in prefill], *body]

    # ---- engines ----------------------------------------------------------------------------------

    def write_config(self, mode: str = "active", **settings: Any) -> None:
        (self.home / "plugins").mkdir(parents=True, exist_ok=True)
        link = self.home / "plugins" / "local-attention-layer"
        if not link.exists():
            link.symlink_to(REPO_ROOT)
        lines = ["context:", "  engine: local-attention-layer", "compression:", "  enabled: false", "local_attention_layer:", f"  mode: {mode}"]
        lines += [f"  {key}: {value}" for key, value in settings.items()]
        (self.home / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.monkeypatch.setenv("HERMES_HOME", str(self.home))

    def engine(self, session: str = "s1", *, mode: Optional[str] = "active", window: int = 65_536, **settings: Any):
        """An engine loaded by Hermes's own plugin loader and bound the way agent init binds it.

        ``mode=None`` reuses the config already written (a restart keeps its config).
        """
        from plugins.context_engine import load_context_engine

        if mode is not None:
            self.write_config(mode, **settings)
        engine = load_context_engine("local-attention-layer")
        assert engine is not None, "Hermes did not load the engine from the scratch home"
        engine = engine.clone_for_agent()
        engine.update_model("work:latest", window)
        engine.bind_session_state(None, session, persistence=self.persistence())
        return engine

    def persistence(self, rows: tuple = ()) -> SimpleNamespace:
        return SimpleNamespace(
            scope=SimpleNamespace(profile_dir=str(self.home)),
            messages=SimpleNamespace(read_transcript=lambda sid, req: rows),
        )

    def send(self, engine: Any, stored: list[dict[str, Any]], prefill: tuple[dict[str, Any], ...] = (),
             request: Optional[list[dict[str, Any]]] = None):
        """One provider call's selection through the real Hermes hook. Returns (request, what is sent)."""
        from agent.conversation_loop import _apply_context_engine_selection

        req = request if request is not None else self.request(stored, prefill)
        agent = SimpleNamespace(context_compressor=engine, session_id=getattr(engine, "_session_id", "") or "-")
        out = _apply_context_engine_selection(agent, req, stored, stored[-1] if stored else None, logger=self.log)
        return req, out

    def respond(self, engine: Any, prompt_tokens: int) -> None:
        engine.update_from_response(
            {"prompt_tokens": prompt_tokens, "completion_tokens": 10, "total_tokens": prompt_tokens + 10})

    def slide(self, engine: Any, stored: list[dict[str, Any]], prompt_tokens: int = 53_000):
        """Send once, report usage above 80% of a 65,536 window, send again: the second call is the cut."""
        self.send(engine, stored)
        self.respond(engine, prompt_tokens)
        return self.send(engine, stored)

    # ---- reading results --------------------------------------------------------------------------

    def events(self, kind: Optional[str] = None) -> list[dict[str, Any]]:
        path = self.home / "local-attention-layer" / "frames.jsonl"
        if not path.is_file():
            return []
        out = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [e for e in out if kind is None or e.get("event") == kind]

    def state(self, session: str = "s1"):
        from local_attention_layer.state import SlideStateStore

        return SlideStateStore(self.home).get(session)

    @staticmethod
    def header_index(messages: list[dict[str, Any]]) -> Optional[int]:
        for i, m in enumerate(messages):
            if isinstance(m.get("content"), str) and m["content"].startswith("[slide frame"):
                return i
        return None

    @staticmethod
    def stubs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [m for m in messages if m.get("role") == "tool" and str(m.get("content", "")).startswith("[slide stub:")]


@pytest.fixture
def kit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Kit:
    return Kit(tmp_path, monkeypatch)


# The hermes commands install.sh --apply-config runs, in order, with the mode as the last word.
APPLY_CONFIG_CALLS = (
    "plugins enable local-attention-layer --no-allow-tool-override",
    "config set context.engine local-attention-layer",
    "config set compression.enabled false",
    "config set plugins.entries.local-attention-layer.settings.mode {mode}",
)


@pytest.fixture
def hermes_standin(tmp_path: Path) -> SimpleNamespace:
    """``HERMES_BIN`` for install.sh: tests/hermes_cli_standin.py run by this interpreter.

    ``env`` goes into the install.sh environment; ``calls()`` lists the hermes calls it made, and
    ``changes()`` the same without the ``config get`` reads.
    """
    import shlex

    bin_dir = tmp_path / "standin-bin"
    bin_dir.mkdir()
    script = bin_dir / "hermes"
    standin = REPO_ROOT / "tests" / "hermes_cli_standin.py"
    script.write_text(f'#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(standin))} "$@"\n',
                      encoding="utf-8")
    script.chmod(0o755)
    log = tmp_path / "hermes-calls.log"

    def calls() -> list[str]:
        return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []

    def changes() -> list[str]:
        return [c for c in calls() if not c.startswith("config get ")]

    return SimpleNamespace(env={"HERMES_BIN": str(script), "LAL_HERMES_LOG": str(log)}, calls=calls,
                           changes=changes, expected=lambda mode: [c.format(mode=mode) for c in APPLY_CONFIG_CALLS])
