#!/usr/bin/env bash
set -euo pipefail
APP_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ODM_ROOT="${ODM_ROOT:-/code}"
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  if [[ "${args[$i]}" == --odm-root && $((i+1)) -lt ${#args[@]} ]]; then
    ODM_ROOT="${args[$((i+1))]}"
  fi
done
if [[ ! -f "$ODM_ROOT/opendm/context.py" ]]; then
  echo "[ERROR] ODM_ROOT is invalid: $ODM_ROOT" >&2
  exit 2
fi
# Match the installed OpenSfM launcher's tcmalloc requirement before Python starts.
OSFM_LAUNCHER="$ODM_ROOT/SuperBuild/install/bin/opensfm/bin/opensfm"
if [[ -f "$OSFM_LAUNCHER" ]] && grep -q tcmalloc "$OSFM_LAUNCHER" && [[ "${LD_PRELOAD:-}" != *tcmalloc* ]]; then
  TCMALLOC="$(find "$ODM_ROOT/SuperBuild/install" /usr/lib /lib -name 'libtcmalloc_minimal.so*' -type f -print -quit 2>/dev/null || true)"
  if [[ -z "$TCMALLOC" ]]; then
    echo '[ERROR] libtcmalloc_minimal is missing; inspect the installed OpenSfM bin/opensfm launcher.' >&2
    exit 2
  fi
  export LD_PRELOAD="$TCMALLOC${LD_PRELOAD:+:$LD_PRELOAD}"
fi
PYTHON_BIN="${ODM_PYTHON:-}"
if [[ -z "$PYTHON_BIN" ]]; then
  for candidate in "$ODM_ROOT/venv/bin/python" "$ODM_ROOT/.venv/bin/python"; do
    if [[ -x "$candidate" ]]; then PYTHON_BIN="$candidate"; break; fi
  done
fi
if [[ -z "$PYTHON_BIN" && -d "$ODM_ROOT/.pixi/envs" ]]; then
  PYTHON_BIN="$(find "$ODM_ROOT/.pixi/envs" -path '*/bin/python' -print -quit)"
fi
PYTHON_BIN="${PYTHON_BIN:-python3}"
export ODM_ROOT PYTHONUTF8=1
export PYTHONPATH="$ODM_ROOT:$APP_DIR${PYTHONPATH:+:$PYTHONPATH}"
cd "$APP_DIR"
exec "$PYTHON_BIN" -m realtime.live_mosaic --odm-root "$ODM_ROOT" "$@"
