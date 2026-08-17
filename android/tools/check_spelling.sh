#!/usr/bin/env bash
# Reproduce the repo's spellcheck CI job locally, before pushing.
#
# .github/workflows/spellcheck.yml runs cspell with `incremental_files_only`, so a
# PR is checked against exactly the files it touches -- which for the Android port
# means a lot of graphics and toolchain vocabulary. android/cspell.json carries that
# vocabulary; this script tells you whether it is complete.
#
# Two things make a naive local run disagree with CI, and both are handled here:
#
#   1. The config and dictionaries are not in this repo. The workflow curls them
#      from Nightblade/pob-dict at run time, so we do too.
#   2. cspell-action@v8 does NOT pin cspell 8. It ships a much newer cspell whose
#      bundled English dictionary is stricter -- `cspell@8` accepts `keystore`,
#      `proguard`, `SRGB` and `treedata` while the action rejects all four. Pin
#      `latest` here or you will get a false pass.
#
# Usage:
#   android/tools/check_spelling.sh              # files changed vs origin/dev
#   android/tools/check_spelling.sh HEAD~1       # files changed in the last commit
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BASE="${1:-origin/dev}"
WORK="${TMPDIR:-/tmp}/pob2-spellcheck"
CONFIG_URL="https://raw.githubusercontent.com/Nightblade/pob-dict/main"

mkdir -p "$WORK"
cd "$WORK"

echo "==> fetching cspell config and dictionaries from pob-dict"
curl --silent --show-error --parallel --remote-name-all \
	"$CONFIG_URL/cspell.json" \
	"$CONFIG_URL/pob-dict.txt" \
	"$CONFIG_URL/poe-dict.txt" \
	"$CONFIG_URL/ignore-dict.txt" \
	"$CONFIG_URL/extra-en-dict.txt" \
	"$CONFIG_URL/contribs-dict.txt"

# Union of committed changes and anything still in the working tree or index, so
# this is useful *before* committing rather than only after.
mapfile -t FILES < <(cd "$REPO" && {
	git diff --name-only "$BASE"...HEAD --
	git diff --name-only HEAD --
	git diff --name-only --cached --
	git ls-files --others --exclude-standard
} | sort -u | while read -r f; do
	[[ -f "$REPO/$f" ]] && echo "$f"
done)

if [[ ${#FILES[@]} -eq 0 ]]; then
	echo "no changed files vs $BASE"
	exit 0
fi

echo "==> checking ${#FILES[@]} changed files (vs $BASE)"
# --root points at the real repo so nested configs like android/cspell.json resolve.
npx --yes cspell@latest lint --no-progress --config "$WORK/cspell.json" \
	--root "$REPO" "${FILES[@]}"
