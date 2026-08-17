#!/usr/bin/env bash
# M0 feasibility spike runner.
#
# Builds LuaJIT and lua-utf8 into a scratch dir (once), then runs the PoB2 engine
# headless with no SimpleGraphic host and reports boot time, recalculation latency
# and heap usage. See android/tools/spike_headless.lua.
#
# Usage: android/tools/run_spike.sh [workdir]
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="${1:-${TMPDIR:-/tmp}/pob2-spike}"
mkdir -p "$WORK"

if [[ ! -x "$WORK/luajit/src/luajit" ]]; then
	echo "==> building LuaJIT into $WORK/luajit"
	[[ -d "$WORK/luajit" ]] || git clone --depth 1 -b v2.1 https://github.com/LuaJIT/LuaJIT.git "$WORK/luajit"
	make -C "$WORK/luajit" -j"$(nproc)" >/dev/null
fi

if [[ ! -f "$WORK/luautf8/lua-utf8.so" ]]; then
	echo "==> building lua-utf8 into $WORK/luautf8"
	[[ -d "$WORK/luautf8" ]] || git clone --depth 1 https://github.com/starwing/luautf8.git "$WORK/luautf8"
	cc -O2 -fPIC -shared -I"$WORK/luajit/src" \
		"$WORK/luautf8/lutf8lib.c" -o "$WORK/luautf8/lua-utf8.so"
fi

echo "==> running spike"
cd "$REPO/src"
LUA_PATH="../runtime/lua/?.lua;../runtime/lua/?/init.lua;./?.lua;;" \
LUA_CPATH="$WORK/luautf8/?.so;;" \
	exec "$WORK/luajit/src/luajit" "$REPO/android/tools/spike_headless.lua"
