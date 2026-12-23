#!/bin/sh
set -eu

genesis=/opt/.venv_genesis/bin/genesis
case "${0##*/}" in
    genesis-backup)
        if [ -r /etc/genesis/backup.env ]; then
            exec /opt/.venv_genesis/bin/python -c '
import os
import shlex
import sys

with open("/etc/genesis/backup.env", encoding="utf-8") as env:
    for line in env:
        name, _, value = line.strip().partition("=")
        if name in ("GEN_DEV_BACKUP_KEY", "GEN_DEV_BACKUP_IV"):
            value = value.strip()
            if value.startswith(("\x27", "\"")):
                value, = shlex.split(value)
            os.environ[name] = value
os.execv(sys.argv[1], sys.argv[1:])
' "$genesis" backup --config /etc/genesis/backup.yaml "$@"
        fi
        exec "$genesis" backup --config /etc/genesis/backup.yaml "$@"
        ;;
    genesis-backup-decrypt)
        exec "$genesis" backup-decrypt "$@"
        ;;
    genesis-backup-list)
        exec "$genesis" backup "$@" list
        ;;
    *)
        echo "Invoke this command via a genesis-backup symlink." >&2
        exit 2
        ;;
esac
