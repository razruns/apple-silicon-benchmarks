#!/bin/sh
# env_capture.sh - capture the hardware / OS / runtime / memory environment of a
# benchmark machine as one JSON object on stdout.
#
# Stdlib tools only (macOS: sw_vers, sysctl, vm_stat, memory_pressure, shasum).
# Deliberately records NO hostname, username or home-directory path, so the
# output is safe to publish.
#
# Usage:
#   sh harness/env_capture.sh [--machine-id ID] [--runtime-bin PATH]
#                             [--runtime-version-cmd "CMD"] [--model-dir DIR]
#                             [--draft-dir DIR] [--label before|after|...]
#
# All options are optional; anything that cannot be read is reported as null.

MACHINE_ID=""
RUNTIME_BIN=""
RUNTIME_VERSION_CMD=""
MODEL_DIR=""
DRAFT_DIR=""
LABEL=""

while [ $# -gt 0 ]; do
  case "$1" in
    --machine-id) MACHINE_ID="$2"; shift 2 ;;
    --runtime-bin) RUNTIME_BIN="$2"; shift 2 ;;
    --runtime-version-cmd) RUNTIME_VERSION_CMD="$2"; shift 2 ;;
    --model-dir) MODEL_DIR="$2"; shift 2 ;;
    --draft-dir) DRAFT_DIR="$2"; shift 2 ;;
    --label) LABEL="$2"; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

json_str() {
  # escape backslashes, quotes, and flatten newlines/tabs
  printf '%s' "$1" | awk 'BEGIN{ORS=""} {gsub(/\\/,"\\\\"); gsub(/"/,"\\\""); gsub(/\t/," "); if (NR>1) printf " "; printf "%s", $0}'
}

qs() { # quoted string or null
  if [ -n "$1" ]; then printf '"'; json_str "$1"; printf '"'; else printf 'null'; fi
}
qn() { # number or null
  case "$1" in
    ''|*[!0-9.-]*) printf 'null' ;;
    *) printf '%s' "$1" ;;
  esac
}

sha256_file() {
  if [ -f "$1" ]; then
    if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1" | awk '{print $1}'
    elif command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'
    fi
  fi
}

dir_bytes() {
  [ -d "$1" ] || return 0
  # follow symlinks (-L) so linked weight shards are counted; weights only
  find -L "$1" -type f \( -name '*.safetensors' -o -name '*.gguf' -o -name '*.bin' -o -name '*.npz' \) -exec stat -L -f %z {} + 2>/dev/null \
    | awk '{s+=$1} END {if (NR) printf "%.0f", s}'
}

OS_NAME=$(uname -s 2>/dev/null)
ARCH=$(uname -m 2>/dev/null)
MACOS_VERSION=$(sw_vers -productVersion 2>/dev/null)
MACOS_BUILD=$(sw_vers -buildVersion 2>/dev/null)
CHIP=$(sysctl -n machdep.cpu.brand_string 2>/dev/null)
HW_MODEL=$(sysctl -n hw.model 2>/dev/null)
MEM_BYTES=$(sysctl -n hw.memsize 2>/dev/null)
CPU_CORES=$(sysctl -n hw.ncpu 2>/dev/null)
GPU_CORES=$(system_profiler SPDisplaysDataType 2>/dev/null | awk -F': ' '/Total Number of Cores/ {print $2; exit}')
WIRED_LIMIT_MB=$(sysctl -n iogpu.wired_limit_mb 2>/dev/null)
SWAP=$(sysctl -n vm.swapusage 2>/dev/null)

VMSTAT=$(vm_stat 2>/dev/null)
vm_field() {
  printf '%s\n' "$VMSTAT" | awk -v key="$1" '
    /page size of/ { for (i=1;i<=NF;i++) if ($i=="of") ps=$(i+1) }
    index($0, key ":") == 1 { v=$NF; gsub(/\./,"",v); print v }
  '
}
PAGE_SIZE=$(printf '%s\n' "$VMSTAT" | awk '/page size of/ { for (i=1;i<=NF;i++) if ($i=="of") {print $(i+1); exit} }')
VM_SWAPOUTS=$(vm_field "Swapouts")
VM_SWAPINS=$(vm_field "Swapins")
VM_PAGEINS=$(vm_field "Pageins")
VM_PAGEOUTS=$(vm_field "Pageouts")
VM_COMPRESSED_STORED=$(vm_field "Pages stored in compressor")
VM_COMPRESSOR_OCC=$(vm_field "Pages occupied by compressor")
VM_COMPRESSIONS=$(vm_field "Compressions")
VM_FREE=$(vm_field "Pages free")
VM_WIRED=$(vm_field "Pages wired down")

MP=$(memory_pressure 2>/dev/null)
MP_FREE_PCT=$(printf '%s\n' "$MP" | awk -F': ' '/free percentage/ {gsub(/%/,"",$2); print $2; exit}')

RUNTIME_VERSION=""
if [ -n "$RUNTIME_VERSION_CMD" ]; then
  RUNTIME_VERSION=$(sh -c "$RUNTIME_VERSION_CMD" 2>/dev/null | head -1)
elif [ -n "$RUNTIME_BIN" ]; then
  RUNTIME_VERSION=$("$RUNTIME_BIN" --version 2>/dev/null | head -1)
fi
RUNTIME_BIN_SHA=""
RUNTIME_ENGINE_SHA=""
if [ -n "$RUNTIME_BIN" ]; then
  REAL_BIN=$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$RUNTIME_BIN" 2>/dev/null || printf '%s' "$RUNTIME_BIN")
  RUNTIME_BIN_SHA=$(sha256_file "$REAL_BIN")
  # If the launcher is a script that execs a versioned install dir, also hash the native engine.
  INSTALL_DIR=$(dirname "$REAL_BIN")
  if [ ! -d "$INSTALL_DIR/engine" ] && head -c 2 "$REAL_BIN" 2>/dev/null | grep -q '#!'; then
    # launcher script: find the versioned install directory it execs
    REF=$(grep -o '"[^"]*/python/bin/python3"' "$REAL_BIN" 2>/dev/null | head -1 | tr -d '"')
    [ -n "$REF" ] && INSTALL_DIR=$(dirname "$(dirname "$(dirname "$REF")")")
  fi
  ENGINE=$INSTALL_DIR/engine/splash
  [ -f "$ENGINE" ] && RUNTIME_ENGINE_SHA=$(sha256_file "$ENGINE")
fi
RUNTIME_COMMIT=""
if [ -n "$RUNTIME_BIN" ]; then
  REL=${INSTALL_DIR:-$(dirname "$RUNTIME_BIN")}/release.json
  [ -f "$REL" ] && RUNTIME_COMMIT=$(awk -F'"' '/"commit"/ {print $4; exit}' "$REL")
fi

MODEL_CONFIG_SHA=""
MODEL_WEIGHT_BYTES=""
if [ -n "$MODEL_DIR" ]; then
  MODEL_CONFIG_SHA=$(sha256_file "$MODEL_DIR/config.json")
  MODEL_WEIGHT_BYTES=$(dir_bytes "$MODEL_DIR")
fi
DRAFT_CONFIG_SHA=""
DRAFT_WEIGHT_BYTES=""
if [ -n "$DRAFT_DIR" ]; then
  DRAFT_CONFIG_SHA=$(sha256_file "$DRAFT_DIR/config.json")
  DRAFT_WEIGHT_BYTES=$(dir_bytes "$DRAFT_DIR")
fi

gb() { # bytes -> GB (decimal-free GiB? use 1e9 GB as SI? We report GiB as GB/1024^3 with 2 decimals)
  case "$1" in ''|*[!0-9]*) printf 'null' ;; *) awk -v b="$1" 'BEGIN{printf "%.2f", b/1073741824}' ;; esac
}

printf '{\n'
printf '  "label": '; qs "$LABEL"; printf ',\n'
printf '  "captured_local": "%s",\n' "$(date +%Y-%m-%dT%H:%M:%S%z)"
printf '  "machine_id": '; qs "$MACHINE_ID"; printf ',\n'
printf '  "os": '; qs "$OS_NAME"; printf ',\n'
printf '  "arch": '; qs "$ARCH"; printf ',\n'
printf '  "macos_version": '; qs "$MACOS_VERSION"; printf ',\n'
printf '  "macos_build": '; qs "$MACOS_BUILD"; printf ',\n'
printf '  "chip": '; qs "$CHIP"; printf ',\n'
printf '  "hw_model": '; qs "$HW_MODEL"; printf ',\n'
printf '  "memory_bytes": '; qn "$MEM_BYTES"; printf ',\n'
printf '  "memory_gib": '; gb "$MEM_BYTES"; printf ',\n'
printf '  "cpu_cores": '; qn "$CPU_CORES"; printf ',\n'
printf '  "gpu_cores": '; qn "$GPU_CORES"; printf ',\n'
printf '  "iogpu_wired_limit_mb": '; qn "$WIRED_LIMIT_MB"; printf ',\n'
printf '  "swapusage": '; qs "$SWAP"; printf ',\n'
printf '  "runtime_version": '; qs "$RUNTIME_VERSION"; printf ',\n'
printf '  "runtime_commit": '; qs "$RUNTIME_COMMIT"; printf ',\n'
printf '  "runtime_launcher_sha256": '; qs "$RUNTIME_BIN_SHA"; printf ',\n'
printf '  "runtime_engine_sha256": '; qs "$RUNTIME_ENGINE_SHA"; printf ',\n'
printf '  "model_config_sha256": '; qs "$MODEL_CONFIG_SHA"; printf ',\n'
printf '  "model_weights_bytes": '; qn "$MODEL_WEIGHT_BYTES"; printf ',\n'
printf '  "model_weights_gib": '; gb "$MODEL_WEIGHT_BYTES"; printf ',\n'
printf '  "draft_config_sha256": '; qs "$DRAFT_CONFIG_SHA"; printf ',\n'
printf '  "draft_weights_bytes": '; qn "$DRAFT_WEIGHT_BYTES"; printf ',\n'
printf '  "draft_weights_gib": '; gb "$DRAFT_WEIGHT_BYTES"; printf ',\n'
printf '  "vm_stat": {\n'
printf '    "page_size_bytes": '; qn "$PAGE_SIZE"; printf ',\n'
printf '    "swapouts": '; qn "$VM_SWAPOUTS"; printf ',\n'
printf '    "swapins": '; qn "$VM_SWAPINS"; printf ',\n'
printf '    "pageins": '; qn "$VM_PAGEINS"; printf ',\n'
printf '    "pageouts": '; qn "$VM_PAGEOUTS"; printf ',\n'
printf '    "pages_stored_in_compressor": '; qn "$VM_COMPRESSED_STORED"; printf ',\n'
printf '    "pages_occupied_by_compressor": '; qn "$VM_COMPRESSOR_OCC"; printf ',\n'
printf '    "compressions": '; qn "$VM_COMPRESSIONS"; printf ',\n'
printf '    "pages_free": '; qn "$VM_FREE"; printf ',\n'
printf '    "pages_wired": '; qn "$VM_WIRED"; printf '\n'
printf '  },\n'
printf '  "memory_pressure_free_pct": '; qn "$MP_FREE_PCT"; printf '\n'
printf '}\n'
