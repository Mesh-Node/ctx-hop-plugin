#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_NAME="local-attention-layer"
# The name this plugin had through 0.2.0. An install under that name is recognised, never overwritten.
LEGACY_NAME="ctx-hop"

PROFILE=""
APPLY_CONFIG=0
UNINSTALL=0
PURGE=0
SHOW_STATUS=0
MODE="dry_run"

usage() {
  cat <<'EOF'
Usage: install.sh [OPTIONS]

Install, inspect, or remove the local-attention-layer Hermes plugin symlink.
Works on macOS and Linux (including Arch / Omarchy).

Options:
  --profile <name>    Target Hermes profile (default: $HERMES_HOME or ~/.hermes).
                      Use "default" for ~/.hermes, or e.g. "hop64" for ~/.hermes/profiles/hop64.
  --apply-config      Back up config.yaml and configure:
                        context.engine: local-attention-layer
                        compression.enabled: false
                        local_attention_layer.mode: <dry_run|active>
                      and ensure local-attention-layer is in plugins.enabled. A mode already set
                      through Hermes's settings editor is updated too, since that one is read first.
                      An existing ctx_hop: section (the plugin's name through 0.2.0) is carried
                      over to local_attention_layer: with its values unchanged.
  --mode <mode>       Mode for --apply-config: dry_run (default) or active.
  --status            Show installation, config, and frames.jsonl telemetry status.
  --uninstall         Remove the plugins/local-attention-layer symlink (keeps logs/state).
  --purge             With --uninstall, also remove the plugin's data folder (state and logs).
  -h, --help          Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)
      PROFILE="${2:-}"
      shift 2
      ;;
    --apply-config)
      APPLY_CONFIG=1
      shift
      ;;
    --mode)
      MODE="${2:-dry_run}"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    --purge)
      PURGE=1
      shift
      ;;
    --status)
      SHOW_STATUS=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

case "$MODE" in
  dry_run|active) ;;
  *)
    echo "Invalid --mode '$MODE' (expected dry_run or active)" >&2
    exit 2
    ;;
esac

resolve_base_root() {
  if [[ -n "${HERMES_HOME:-}" ]]; then
    printf '%s\n' "$HERMES_HOME"
  else
    printf '%s\n' "${HOME}/.hermes"
  fi
}

resolve_target_home() {
  local base_root
  base_root="$(resolve_base_root)"
  if [[ -z "$PROFILE" ]]; then
    printf '%s\n' "$base_root"
  elif [[ "$PROFILE" == "default" ]]; then
    if [[ "$(basename "$(dirname "$base_root")")" == "profiles" ]]; then
      dirname "$(dirname "$base_root")"
    else
      printf '%s\n' "$base_root"
    fi
  else
    if [[ "$(basename "$(dirname "$base_root")")" == "profiles" ]]; then
      printf '%s/profiles/%s\n' "$(dirname "$(dirname "$base_root")")" "$PROFILE"
    else
      printf '%s/profiles/%s\n' "$base_root" "$PROFILE"
    fi
  fi
}

find_python() {
  local base_root candidate
  base_root="$(resolve_base_root)"
  for candidate in \
    "${base_root}"/installs/*/environments/*/venv/bin/python \
    "${HOME}"/.hermes/installs/*/environments/*/venv/bin/python \
    "${base_root}/hermes-agent/.venv/bin/python" \
    "${HOME}/.hermes/hermes-agent/.venv/bin/python"; do
    if [[ -x "$candidate" ]]; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  echo "Error: python3 not found" >&2
  exit 1
}

TARGET_HOME="$(resolve_target_home)"
PLUGIN_DEST="${TARGET_HOME}/plugins/${PLUGIN_NAME}"
LEGACY_DEST="${TARGET_HOME}/plugins/${LEGACY_NAME}"
# Same rule as data_dir_for() in config.py: a home that already holds ctx-hop/state.sqlite3 and has no
# local-attention-layer/ folder keeps using the old folder.
DATA_DIR="${TARGET_HOME}/${PLUGIN_NAME}"
if [[ ! -e "$DATA_DIR" && -f "${TARGET_HOME}/${LEGACY_NAME}/state.sqlite3" ]]; then
  DATA_DIR="${TARGET_HOME}/${LEGACY_NAME}"
fi
CONFIG_PATH="${TARGET_HOME}/config.yaml"

if [[ "$SHOW_STATUS" -eq 1 ]]; then
  echo "Target home : ${TARGET_HOME}"
  if [[ -L "$PLUGIN_DEST" ]]; then
    echo "Plugin link : ${PLUGIN_DEST} -> $(readlink "$PLUGIN_DEST")"
  elif [[ -d "$PLUGIN_DEST" ]]; then
    echo "Plugin dir  : ${PLUGIN_DEST} (directory, not symlink)"
  else
    echo "Plugin link : not installed"
  fi
  if [[ -e "$LEGACY_DEST" || -L "$LEGACY_DEST" ]]; then
    echo "Old install : ${LEGACY_DEST} is still present (the plugin's name through 0.2.0)"
  fi
  echo "Data folder : ${DATA_DIR}"
  if [[ -f "${DATA_DIR}/frames.jsonl" ]]; then
    line_count="$(wc -l < "${DATA_DIR}/frames.jsonl" | tr -d ' ')"
    echo "Frames log  : ${DATA_DIR}/frames.jsonl (${line_count} entries)"
  else
    echo "Frames log  : none"
  fi
  if [[ -f "$CONFIG_PATH" ]]; then
    PY_BIN="$(find_python)"
    "$PY_BIN" - "$CONFIG_PATH" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
try:
    try:
        import yaml
    except ImportError:
        _hermes_repo = Path.home() / ".hermes" / "hermes-agent"
        if _hermes_repo.is_dir() and str(_hermes_repo) not in sys.path:
            sys.path.insert(0, str(_hermes_repo))
        import hermes_yaml as yaml
    data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
except Exception as exc:
    print(f"Config      : unreadable ({exc})")
    sys.exit(0)
ctx_eng = (data.get("context") or {}).get("engine")
comp_en = (data.get("compression") or {}).get("enabled")
# Same order as settings_sources() in config.py: the first place that sets mode supplies it.
def _map(value):
    return value if isinstance(value, dict) else {}
managed = _map(_map(_map(_map(data.get("plugins")).get("entries")).get("local-attention-layer")).get("settings"))
sources = [("plugins.entries.local-attention-layer.settings", managed),
           ("local_attention_layer", _map(data.get("local_attention_layer"))),
           ("ctx_hop", _map(data.get("ctx_hop")))]
where, hop_mode = next(((name, src["mode"]) for name, src in sources if src.get("mode") is not None), ("default", "dry_run"))
print(f"Config      : context.engine={ctx_eng!r}, compression.enabled={comp_en!r}, mode={hop_mode!r} (from {where})")
PY
  else
    echo "Config      : ${CONFIG_PATH} (missing)"
  fi
  exit 0
fi

if [[ "$UNINSTALL" -eq 1 ]]; then
  if [[ -L "$PLUGIN_DEST" ]]; then
    rm -f "$PLUGIN_DEST"
    echo "Removed symlink: ${PLUGIN_DEST}"
  elif [[ -e "$PLUGIN_DEST" ]]; then
    echo "Refusing to remove non-symlink at ${PLUGIN_DEST}; inspect manually." >&2
    exit 1
  else
    echo "Not installed at ${PLUGIN_DEST}"
  fi
  if [[ "$PURGE" -eq 1 && -d "$DATA_DIR" ]]; then
    rm -rf "$DATA_DIR"
    echo "Purged data directory: ${DATA_DIR}"
  fi
  exit 0
fi

mkdir -p "${TARGET_HOME}/plugins"

# A symlink at plugins/ctx-hop is this script's own link from before the rename. Left in place, the same
# code would load twice under two names, so it is replaced by the new link. A real directory there came
# from `hermes plugins install` and is left alone.
if [[ -L "$LEGACY_DEST" ]]; then
  rm -f "$LEGACY_DEST"
  echo "Removed old symlink: ${LEGACY_DEST}"
elif [[ -e "$LEGACY_DEST" ]]; then
  echo "Note: ${LEGACY_DEST} is an installed copy under the old name. Remove it with: hermes plugins remove ${LEGACY_NAME}"
fi

if [[ -L "$PLUGIN_DEST" ]]; then
  current_target="$(readlink "$PLUGIN_DEST")"
  if [[ "$current_target" != "$SCRIPT_DIR" ]]; then
    rm -f "$PLUGIN_DEST"
    ln -s "$SCRIPT_DIR" "$PLUGIN_DEST"
    echo "Updated symlink: ${PLUGIN_DEST} -> ${SCRIPT_DIR}"
  else
    echo "Symlink already current: ${PLUGIN_DEST} -> ${SCRIPT_DIR}"
  fi
elif [[ -e "$PLUGIN_DEST" ]]; then
  echo "Refusing to overwrite existing non-symlink at ${PLUGIN_DEST}" >&2
  exit 1
else
  ln -s "$SCRIPT_DIR" "$PLUGIN_DEST"
  echo "Installed symlink: ${PLUGIN_DEST} -> ${SCRIPT_DIR}"
fi

if [[ "$APPLY_CONFIG" -eq 1 ]]; then
  PY_BIN="$(find_python)"
  if [[ -f "$CONFIG_PATH" ]]; then
    ts="$(date +%Y%m%dT%H%M%S)"
    cp "$CONFIG_PATH" "${CONFIG_PATH}.bak-${PLUGIN_NAME}-${ts}"
    echo "Backed up config: ${CONFIG_PATH}.bak-${PLUGIN_NAME}-${ts}"
  fi
  "$PY_BIN" - "$CONFIG_PATH" "$MODE" <<'PY'
import sys
from pathlib import Path

cfg_path = Path(sys.argv[1])
mode = sys.argv[2]

try:
    import yaml
except ImportError:
    import sys as _sys
    _hermes_repo = Path.home() / ".hermes" / "hermes-agent"
    if _hermes_repo.is_dir() and str(_hermes_repo) not in _sys.path:
        _sys.path.insert(0, str(_hermes_repo))
    import hermes_yaml as yaml

if cfg_path.is_file():
    loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8-sig"))
    data = loaded if isinstance(loaded, dict) else {}
else:
    data = {}

ctx = data.setdefault("context", {})
if not isinstance(ctx, dict):
    ctx = {}
    data["context"] = ctx
NAME, LEGACY_NAME = "local-attention-layer", "ctx-hop"
SECTION, LEGACY_SECTION = "local_attention_layer", "ctx_hop"
ctx["engine"] = NAME

comp = data.setdefault("compression", {})
if not isinstance(comp, dict):
    comp = {}
    data["compression"] = comp
comp["enabled"] = False

# Settings an older install wrote under ctx_hop move to the new section name with their values unchanged.
if not (isinstance(data.get(SECTION), dict) and data.get(SECTION)) and isinstance(data.get(LEGACY_SECTION), dict):
    data[SECTION] = data.pop(LEGACY_SECTION)
hop = data.setdefault(SECTION, {})
if not isinstance(hop, dict):
    hop = {}
    data[SECTION] = hop
hop["mode"] = mode

# context.engine loads the engine on its own. The /hop command and the dashboard routes come from the
# general plugin system, which only loads plugins named in plugins.enabled.
plugins = data.get("plugins")
if not isinstance(plugins, dict):
    plugins = {}
    data["plugins"] = plugins
if not isinstance(plugins.get("enabled"), list):
    plugins["enabled"] = []
# One enabled copy: the old name leaves the list as the new one enters it.
plugins["enabled"] = [p for p in plugins["enabled"] if p != LEGACY_NAME]
if NAME not in plugins["enabled"]:
    plugins["enabled"].append(NAME)
disabled = plugins.get("disabled")
if isinstance(disabled, list) and NAME in disabled:
    plugins["disabled"] = [p for p in disabled if p != NAME]

# A mode set through Hermes's settings editor is read before the section above. Where one is set,
# --mode has to land there as well, or it would have no effect.
entries = plugins.get("entries")
managed = ((entries.get(NAME) or {}).get("settings") if isinstance(entries, dict) and isinstance(entries.get(NAME), dict) else None)
if isinstance(managed, dict) and managed.get("mode") is not None:
    managed["mode"] = mode

cfg_path.parent.mkdir(parents=True, exist_ok=True)
cfg_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
print(f"Updated {cfg_path}: context.engine={NAME!r}, compression.enabled=False, {SECTION}.mode={mode!r}")
PY
fi

echo "Done. Next: restart or reload Hermes Desktop plugins if open."
