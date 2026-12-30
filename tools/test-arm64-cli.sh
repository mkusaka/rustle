#!/usr/bin/env bash
set -euo pipefail
exec "$(dirname "$0")/test-cross-cli.sh" "${1:?expected a Cranelift plugin path}" aarch64
