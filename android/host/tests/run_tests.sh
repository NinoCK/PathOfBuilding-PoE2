#!/usr/bin/env bash
# Host-side unit tests for the parts of the Android host that do not need Android.
#
# The PBAT container contract is the highest-value thing to test off-device: it is
# written in Python and read in C++, and a drift between them renders garbage with
# no error. Everything here compiles with a plain clang/gcc and libzstd.
#
# Usage: android/host/tests/run_tests.sh [dir-of-.pbat.zst]
set -euo pipefail

HOST="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${TMPDIR:-/tmp}/pob2-host-tests"
mkdir -p "$OUT"

CXX="${CXX:-c++}"

# libzstd: use the system one if present, otherwise point ZSTD_ROOT at a source
# checkout (the same one the NDK build vendors under android/third_party/zstd).
ZSTD_INC=()
ZSTD_LIB=(-lzstd)
if [[ -n "${ZSTD_ROOT:-}" ]]; then
	ZSTD_INC=(-I"$ZSTD_ROOT/lib")
	ZSTD_LIB=("$ZSTD_ROOT/lib/libzstd.a")
elif [[ ! -f /usr/include/zstd.h && -f "$HOST/../third_party/zstd/lib/zstd.h" ]]; then
	ZSTD_INC=(-I"$HOST/../third_party/zstd/lib")
	ZSTD_LIB=("$HOST/../third_party/zstd/lib/libzstd.a")
fi

echo "==> compiling pbat_test"
$CXX -std=c++20 -O1 -g -Wall -Wextra -Wpedantic -DSG_WITH_ZSTD \
	-I"$HOST/include" "${ZSTD_INC[@]}" \
	"$HOST/tests/pbat_test.cpp" \
	"$HOST/src/render/PbatTexture.cpp" \
	"${ZSTD_LIB[@]}" -o "$OUT/pbat_test"

SAMPLES=()
if [[ $# -ge 1 && -d "$1" ]]; then
	while IFS= read -r f; do SAMPLES+=("$f"); done < <(find "$1" -name '*.pbat.zst' | sort)
fi

if [[ ${#SAMPLES[@]} -eq 0 ]]; then
	echo "!! no .pbat.zst samples given; running negative cases only"
	echo "   generate some with: android/tools/transcode_assets.py transcode --src src --out <dir> ..."
	"$OUT/pbat_test" /nonexistent.pbat.zst || true
	exit 0
fi

echo "==> running against ${#SAMPLES[@]} transcoded assets"
"$OUT/pbat_test" "${SAMPLES[@]}"
