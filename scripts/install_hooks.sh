#!/bin/sh
# Install this repo's git hooks. Run once after cloning.
#   sh scripts/install_hooks.sh
set -e
root=$(git rev-parse --show-toplevel)
hook="$root/.git/hooks/pre-commit"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$root/scripts/check_agent_doc_sync.sh" > "$hook"
chmod +x "$hook" "$root/scripts/check_agent_doc_sync.sh"
echo "installed pre-commit -> scripts/check_agent_doc_sync.sh"
