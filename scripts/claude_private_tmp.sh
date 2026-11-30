#!/bin/sh
# Run the Claude CLI with its own empty /tmp (Linux, needs root or user namespaces).
# Parallel benchmark runs otherwise share /tmp and can overwrite each other's page images.
REAL="${ARENA_REAL_CLAUDE:?set ARENA_REAL_CLAUDE}"
exec unshare -m sh -c 'mount -t tmpfs -o size=4g tmpfs /tmp && exec "$0" "$@"' "$REAL" "$@"
