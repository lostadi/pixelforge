#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$#" -eq 0 ]; then set -- install; fi
if command -v python3 >/dev/null 2>&1; then
    exec python3 "$root/bundle.py" "$@"
fi
exec python "$root/bundle.py" "$@"
