#!/usr/bin/env bash
set -euo pipefail
exec "$(dirname "$0")/test-cross-std.sh" "${1:?expected a Cranelift plugin path}" aarch64
