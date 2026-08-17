# Path of Building 2 — Android port

An Android build of PoB2 that keeps the existing Lua application and replaces the
host underneath it. Kotlin owns the Android surface, C++/NDK replaces SimpleGraphic,
and the ~1.47M lines of Lua in `src/` run unmodified.

Everything here is additive. No file outside `android/` is modified, so merges from
upstream `dev` stay clean.

---

## Status

This is an early-stage port. What is **built and verified** versus **designed but not
yet implemented** is listed explicitly below — nothing in this directory has been
compiled against a real Android SDK/NDK yet.

| Component | Status |
|---|---|
| M0 engine spike (`tools/spike_headless.lua`) | **Verified** — runs, numbers below |
| Asset transcoder (`tools/transcode_assets.py`) | **Verified** — analyze + transcode both run against real assets |
| PBAT container reader (`host/src/render/PbatTexture.cpp`) | **Verified** — compiles, 100+ contract checks pass |
| Gradle / CMake / manifest scaffold | Written, **not yet built** (needs SDK + NDK) |
| C++ renderer, text, input, subscripts | **Not yet implemented** |
| Kotlin Activity, surface, IME, asset packs | **Not yet implemented** |

---

## Verified results

### The Lua engine runs unmodified with no host at all

`tools/run_spike.sh` builds LuaJIT and `lua-utf8`, then runs the real application
headless through `src/HeadlessWrapper.lua` — no SimpleGraphic, no renderer, no
stubs beyond what upstream already ships for its own test suite. It boots, loads
tree `0_5`, loads uniques and rares, creates a build, equips items, sockets gems,
allocates passive nodes, and computes stats.

Measured on x86-64 Linux, LuaJIT 2.1 with JIT enabled:

| Phase | CPU time |
|---|---|
| Boot: engine + all data + tree 0_5 | 3169 ms |
| `newBuild()` | 357 ms |
| Equip item + socket skill + recalculate | 72 ms |
| Full recalculation frame (steady state) | 52 ms |
| Allocate 30 passive nodes + recalculate | 1677 ms |

| Memory | |
|---|---|
| Lua heap after boot | 228 MiB |
| Lua heap after a full GC | 126 MiB |

This is the core premise of the port, and it holds. **The arm64 leg is still
unproven** — see Risks.

### Texture transcoding brings the art within a mobile budget

`tools/transcode_assets.py analyze` measures exactly what the GPU would hold.
PoB2's art is zstd-compressed DDS **texture arrays** in BC7 and BC1 — 113 BC7,
57 BC1, 6 RGBA8 — and neither BC7 (`GL_EXT_texture_compression_bptc`) nor BC1
(`GL_EXT_texture_compression_s3tc`) is dependable on Android. ASTC LDR is.

Only one tree version is resident at a time:

| Tree version | Now (BCn + RGBA8 PNG) | After (ASTC) |
|---|---|---|
| 0_1 | 270.3 MB | 58.2 MB |
| 0_2 | 265.0 MB | 47.8 MB |
| 0_3 | 269.1 MB | 51.3 MB |
| 0_4 | 413.4 MB | 66.2 MB |
| **0_5 (latest)** | **420.2 MB** | **67.9 MB** |
| all assets, all versions | 1687.7 MB | 304.8 MB |

A working session is tree 0_5 (67.9 MB) + gem art (11.5 MB) + UI chrome (1.8 MB)
≈ **81 MB of GPU textures**, against ~420 MB unported.

The single biggest win: `ascendancy-background_1500_1500_BC7` is 1500² × 11 mips ×
**35 array layers** = 100.3 MB, and becomes **6.3 MB**.

### Block sizes are measured, not guessed

PSNR of a transcoded layer against the decoded BCn source (`astcenc -thorough`):

| Asset | 4×4 | 5×4 | 5×5 | 6×6 | 8×8 |
|---|---|---|---|---|---|
| skill icon 128 | **57.5** | 42.4 | 36.5 | 32.7 | 28.0 |
| gem icon 64 | **58.0** | 42.9 | 37.6 | — | — |
| mastery effect 776 | 58.0 | — | — | 51.1 | **48.1** |
| bytes/texel | 1.00 | 0.80 | 0.64 | 0.44 | 0.25 |

Icons fall off a cliff below 4×4 — small, high-contrast, hard alpha edges, no middle
ground. Smooth backdrops hold up to 8×8, which is where the memory actually comes
from. Note ASTC 4×4 is *larger* than the BC1 it replaces (1.0 vs 0.5 bytes/texel);
that is accepted because the icon arrays are a few MB while the backdrops pay for
everything.

### The container contract is tested across languages

The PBAT container is written in Python and read in C++ — exactly the kind of
interface that drifts silently and then renders garbage. `host/tests/run_tests.sh`
compiles the real reader and runs it against real transcoded assets, independently
re-deriving the ASTC block math rather than trusting the loader's own arithmetic.

Covered: header validation, per-mip size against block math, chunk layer counts
summing to the total, the last level ending exactly at the payload end,
`stackIdx → (chunk, slice)` round-tripping, and four malformed-input rejections.
The multi-chunk and short-final-chunk paths are exercised via `--layers-per-chunk`.

```
$ android/host/tests/run_tests.sh <dir-of-pbat-files>
79 checks, 0 failures
```

---

## Why chunking exists

GLES 3.0 only guarantees `GL_MAX_ARRAY_TEXTURE_LAYERS == 256`. Seven of PoB2's
arrays exceed it:

```
623 layers  src/Data/Skills/gem-icons_64_64_BC1.dds.zst
354 layers  src/TreeData/0_5/skills_128_128_BC1.dds.zst
354 layers  src/TreeData/0_5/skills-disabled_128_128_BC1.dds.zst
329 layers  src/TreeData/0_4/skills_128_128_BC1.dds.zst
329 layers  src/TreeData/0_4/skills-disabled_128_128_BC1.dds.zst
289 layers  src/TreeData/0_3/skills_128_128_BC1.dds.zst
289 layers  src/TreeData/0_3/skills-disabled_128_128_BC1.dds.zst
```

Real devices report 2048, but relying on that ships a black screen to whoever does
not. The transcoder splits at build time; the runtime maps a logical `stackIdx`
(the trailing `DrawImage` argument, `src/Classes/PassiveTreeView.lua:1342`) onto
`(chunk, slice)` and never has to ask the driver.

---

## Layout

```
android/
  app/            Kotlin application module, Gradle signing + flavors
  host/           C++ NDK host: the SimpleGraphic replacement
    include/sg/   public headers
    src/render/   texture loading, batched 2D renderer
    tests/        off-device unit tests (no Android needed)
  packs/          Play Asset Delivery modules, one per tree version
  tools/          build-time asset pipeline and the M0 spike
  third_party/    vendored native deps (LuaJIT, curl, zstd, ...)
```

## Building

Requires the Android SDK (API 35) and NDK r27. Neither is needed for the tools or
the host unit tests.

```bash
# M0 spike — builds LuaJIT + lua-utf8 into a scratch dir, runs the engine headless
android/tools/run_spike.sh

# Asset residency report — no astcenc required
python3 android/tools/transcode_assets.py analyze --src src

# Transcode (long; intended for CI)
python3 android/tools/transcode_assets.py transcode \
    --src src --out android/build/assets --astcenc /path/to/astcenc

# Host unit tests
ZSTD_ROOT=/path/to/zstd android/host/tests/run_tests.sh <dir-of-pbat-files>

# Reproduce the spellcheck CI job before pushing
android/tools/check_spelling.sh

# The app itself
cd android && ./gradlew assembleGithubRelease
```

`check_spelling.sh` exists because two things make a naive local `cspell` run
disagree with CI. The config and dictionaries are not in this repo — the workflow
curls them from `Nightblade/pob-dict` at run time. And `cspell-action@v8` does *not*
pin cspell 8: it ships a much newer cspell whose bundled English dictionary is
stricter, so `cspell@8` accepts `keystore`, `proguard`, `SRGB` and `treedata` while
CI rejects all four. The script pins `cspell@latest` and fetches the real
dictionaries, so a local pass means a CI pass.

Android vocabulary lives in `android/cspell.json`. cspell merges a nested config for
files beneath it even when `--config` is passed explicitly, which is what the
workflow does — so this needs no change to the shared workflow or dictionary repo,
and cannot mask typos in the Lua application.

## Signing

Two channels, one certificate, so users can move between them without
uninstalling. Nothing secret lives in the repo — CI decodes a base64 keystore
secret and exports `POB_KEYSTORE`, `POB_KEYSTORE_PASSWORD`, `POB_KEY_ALIAS`,
`POB_KEY_PASSWORD`. A local build without them falls back to the debug key.

Users verify a release with:

```bash
apksigner verify --verbose --print-certs PathOfBuilding-PoE2-<ver>.apk
sha256sum -c PathOfBuilding-PoE2-<ver>.apk.sha256
```

The certificate SHA-256 fingerprint is published in every release's notes; it must
not change between releases.

## Risks still open

1. **LuaJIT's JIT on Android arm64.** Verified working on x86-64 Linux, unverified
   on-device. If the JIT is blocked by a device's memory policy the interpreter
   fallback is several times slower and the 52 ms recalculation becomes untenable.
   `--no-jit` already exists upstream (`src/Modules/Main.lua:37-40`).
2. **Phone-first layout.** The Lua UI assumes a desktop window: a hard-coded 312 px
   sidebar (`src/Modules/Build.lua:1347-1352`) and an options popup wanting 850 px of
   height (`src/Modules/Main.lua:894`). `main.portraitMode` already exists and already
   drives reflow in five tabs, which is the seam to widen — but portrait parity is
   real work, not a side effect.
3. **Total process memory.** 81 MB of textures plus a 126–228 MB Lua heap is
   ~210–310 MB before anything else. Fine on 4 GB, tight below.
4. **Hover-dependent UX.** 131 tooltip sites and 54 `IsMouseOver` call sites, plus
   the tree's hover-driven path preview. Touch-and-hold maps to hover, but this needs
   real usability testing.
5. **Play policy.** A third-party Path of Exile 2 tool bundling GGG's extracted art
   carries trademark and IP risk. The GitHub APK should ship first.
