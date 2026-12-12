#!/usr/bin/env bash
# Build + sync hub SPA clients into hub/ (Fly / Docker / make_zip prep).
# Usage: ./build_clients.sh [CLIENT ...]
#   CLIENT: worklist | reporting | ihe-aira | classroom | hands-hover |
#           ira | slicerlive | slicer-mirror | ohif | slim | website
#   No args → all clients. Also: --only CLIENT (repeatable).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
exec python "$ROOT/scripts/build_all_clients.py" "$@"
