#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
exec "${PYTHON:-python3}" -m a4_d05_transfer "$@"
