#!/bin/sh
# CLAUDE.md and AGENTS.md are the same operating contract under two names.
# Claude Code auto-loads the first; other agents read the second. They must not drift.
# Installed as a pre-commit hook by scripts/install_hooks.sh.
set -e
root=$(git rev-parse --show-toplevel)
a="$root/CLAUDE.md"
b="$root/AGENTS.md"
[ -f "$a" ] && [ -f "$b" ] || exit 0
if ! diff -q "$a" "$b" >/dev/null 2>&1; then
    echo "pre-commit: CLAUDE.md and AGENTS.md have drifted." >&2
    echo "  They must stay byte-identical. Diff:" >&2
    diff "$a" "$b" >&2 || true
    echo "  Fix: edit one, then  cp CLAUDE.md AGENTS.md  (or the reverse)." >&2
    exit 1
fi
