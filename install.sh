#!/bin/sh
# Run from a downloaded copy of the public commands.
set -eu
exec python3 "$(dirname "$0")/scripts/install.py" "$@"
