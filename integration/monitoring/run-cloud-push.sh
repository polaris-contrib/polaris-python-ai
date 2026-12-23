#!/usr/bin/env bash
# Run monitoring verification in Push mode, used by cloud packages.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

for argument in "$@"; do
    case "$argument" in
        --mode|--mode=*)
            printf 'ERROR: run-cloud-push.sh always uses --mode push\n' >&2
            exit 2
            ;;
    esac
done

exec "${SCRIPT_DIR}/run-local.sh" --mode push "$@"
