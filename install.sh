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
                      Use "default" for ~/.hermes, or e.g. "work" for ~/.hermes/profiles/work.
  --apply-config      Back up config.yaml, then run these hermes commands for the target profile:
                        hermes plugins enable local-attention-layer
                        hermes config set context.engine local-attention-layer
                        hermes config set compression.enabled false
                        hermes config set plugins.entries.local-attention-layer.settings.mode <mode>
                      Each command changes only its own key and keeps the rest of config.yaml,
                      comments included. An existing ctx_hop: section (the plugin's name through
                      0.2.0) is left as it is; the engine still reads it.
  --mode <mode>       Mode for --apply-config: dry_run (default) or active.
  --status            Show installation, config, and frames.jsonl telemetry status.
  --uninstall         Remove the plugins/local-attention-layer symlink (keeps logs/state).
  --purge             With --uninstall, also remove the plugin's data folder (state and logs).
  -h, --help          Show this help message.

--apply-config and --status run the hermes command from PATH, or the one named by $HERMES_BIN.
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

find_hermes() {
  if [[ -n "${HERMES_BIN:-}" ]]; then
    printf '%s\n' "$HERMES_BIN"
  elif command -v hermes >/dev/null 2>&1; then
    command -v hermes
  else
    echo "Error: the hermes command is not on PATH. Set HERMES_BIN to its path." >&2
    exit 1
  fi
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

HERMES_CMD=""
if [[ "$APPLY_CONFIG" -eq 1 ]]; then
  # Resolved before anything changes, so a missing hermes stops the script with nothing half done.
  HERMES_CMD="$(find_hermes)"
fi

# Read one key with `hermes config get`. Prints the value; returns non-zero when the key is not set.
config_get() {
  HERMES_HOME="$TARGET_HOME" "$HERMES_CMD" config get "$1" </dev/null 2>/dev/null
}

# Run one hermes command for the target home. Its output is shown only when it fails.
run_hermes() {
  local out
  if ! out="$(HERMES_HOME="$TARGET_HOME" "$HERMES_CMD" "$@" </dev/null 2>&1)"; then
    printf '%s\n' "$out" >&2
    echo "Error: 'hermes $*' failed for ${TARGET_HOME}" >&2
    exit 1
  fi
  echo "  hermes $*"
}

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
  if [[ ! -f "$CONFIG_PATH" ]]; then
    echo "Config      : ${CONFIG_PATH} (missing)"
  elif ! HERMES_CMD="$(find_hermes 2>/dev/null)"; then
    echo "Config      : not read (the hermes command is not on PATH; set HERMES_BIN)"
  else
    ctx_eng="$(config_get context.engine || echo unset)"
    comp_en="$(config_get compression.enabled || echo unset)"
    # Same order as settings_sources() in config.py: the first place that sets mode supplies it.
    where="default"
    slide_mode="dry_run"
    for source in "plugins.entries.${PLUGIN_NAME}.settings" "local_attention_layer" "ctx_hop"; do
      if value="$(config_get "${source}.mode")" && [[ -n "$value" ]]; then
        where="$source"
        slide_mode="$value"
        break
      fi
    done
    echo "Config      : context.engine='${ctx_eng}', compression.enabled=${comp_en}, mode='${slide_mode}' (from ${where})"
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
# code would load twice under two names, so it is replaced by the new link. Hermes does not remove a link
# that points outside its plugins folder (`hermes plugins remove` says to delete the link), so the script
# deletes its own link. A real directory there came from `hermes plugins install` and is left alone.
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
  if [[ -f "$CONFIG_PATH" ]]; then
    ts="$(date +%Y%m%dT%H%M%S)"
    cp "$CONFIG_PATH" "${CONFIG_PATH}.bak-${PLUGIN_NAME}-${ts}"
    echo "Backed up config: ${CONFIG_PATH}.bak-${PLUGIN_NAME}-${ts}"
  fi
  echo "Setting config through the hermes CLI (only these keys change):"
  # plugins.enabled registers /slide and the dashboard routes; context.engine loads the engine.
  run_hermes plugins enable "$PLUGIN_NAME" --no-allow-tool-override
  run_hermes config set context.engine "$PLUGIN_NAME"
  run_hermes config set compression.enabled false
  # Hermes keeps plugin settings under plugins.entries.<plugin>.settings, the first place the engine reads.
  run_hermes config set "plugins.entries.${PLUGIN_NAME}.settings.mode" "$MODE"
fi

echo "Done. Next: restart the gateway, and restart Hermes Desktop if it is open."
