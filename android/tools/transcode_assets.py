#!/usr/bin/env python3
"""
Transcode PoB2's desktop textures into a mobile-GPU-friendly form.

Why this exists
---------------
PoB2 ships its passive-tree and gem art as zstd-compressed DDS *texture arrays*
using BC7 and BC1 (`<name>_<w>_<h>_<FORMAT>.dds.zst`).  Neither format is
dependable on Android: BC7 needs `GL_EXT_texture_compression_bptc` and BC1 needs
`GL_EXT_texture_compression_s3tc`, and both are optional extensions there.
ASTC LDR is core in GLES 3.2 and available essentially everywhere via
`KHR_texture_compression_astc_ldr`.

Transcoding also fixes the footprint problem.  Tree version 0_5 alone decompresses
to ~207 MB of DDS plus ~160 MB of PNG-as-RGBA8, which will not fit in a mobile
process alongside a ~130 MB Lua heap.

The Lua never learns about any of this: `ddsCoords` -> `stackIdx` indexing
(src/Classes/PassiveTree.lua:129-162) and the `_W_H_FORMAT` naming convention are
preserved, so only the payload the host loader reads changes.

Container format ("PBAT" v2)
----------------------------
A minimal purpose-built container, zstd-compressed whole-file to match the
existing `.zst` convention.  The C++ loader for this is ~80 lines.

    offset  size  field
    0       4     magic 'PBAT'
    4       2     version (=2)
    6       2     gl_internal_format (e.g. 0x93B4 COMPRESSED_RGBA_ASTC_6x6)
    8       4     width
    12      4     height
    16      4     mip_levels
    20      4     array_layers        total logical layers
    24      4     layers_per_chunk    <= GLES 3.0's guaranteed 256
    28      4     chunk_count         ceil(array_layers / layers_per_chunk)
    32      ...   level index: mip_levels x uint32 byte-length of ONE layer at
                  that mip, tightly packed, mip 0 first
    ...     ...   payload: for each chunk, for each mip level, for each layer
                  within that chunk, the ASTC blocks.  Chunk-major then
                  mip-major matches one glTexStorage3D + per-level
                  glCompressedTexSubImage3D per texture object.

Chunking exists because GLES 3.0 only guarantees GL_MAX_ARRAY_TEXTURE_LAYERS
of 256, and seven of PoB2's arrays exceed that -- gem-icons_64_64_BC1 has 623
layers.  Splitting at build time keeps the runtime simple: the loader creates
`chunk_count` texture objects and `DrawImage(h, ..., stackIdx)` selects
chunk `stackIdx / layers_per_chunk`, slice `stackIdx % layers_per_chunk`.

Usage
-----
    # No astcenc needed - reports exact residency before and after.
    transcode_assets.py analyze  --src ../../src

    # Full conversion (long; intended for CI).
    transcode_assets.py transcode --src ../../src --out build/assets --astcenc /path/to/astcenc

    # Validate the pipeline on a subset.
    transcode_assets.py transcode --src ../../src --out /tmp/t --limit 3 --max-layers 4
"""

from __future__ import annotations

import argparse
import json
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

try:
    import zstandard
except ImportError:
    sys.exit("need `pip install zstandard`")

DDS_MAGIC = b"DDS "
DXT10_FOURCC = b"DX10"

# DXGI formats we expect to see in PoB2's assets.
DXGI_BC1_UNORM = 71
DXGI_BC1_UNORM_SRGB = 72
DXGI_BC7_UNORM = 98
DXGI_BC7_UNORM_SRGB = 99
DXGI_R8G8B8A8_UNORM = 28
DXGI_R8G8B8A8_UNORM_SRGB = 29

DXGI_NAMES = {
    DXGI_BC1_UNORM: "BC1_UNORM",
    DXGI_BC1_UNORM_SRGB: "BC1_UNORM_SRGB",
    DXGI_BC7_UNORM: "BC7_UNORM",
    DXGI_BC7_UNORM_SRGB: "BC7_UNORM_SRGB",
    DXGI_R8G8B8A8_UNORM: "R8G8B8A8_UNORM",
    DXGI_R8G8B8A8_UNORM_SRGB: "R8G8B8A8_UNORM_SRGB",
}

# GL internal formats for the ASTC block sizes we target.
GL_ASTC = {
    (4, 4): 0x93B0,
    (5, 5): 0x93B2,
    (6, 6): 0x93B4,
    (8, 8): 0x93B7,
}

# GL_MAX_TEXTURE_SIZE is only guaranteed to be 2048 on GLES 3.0, and
# ascendancy-background_4000_4000 exceeds that on low-end parts.
MAX_DIM = 2048

# GL_MAX_ARRAY_TEXTURE_LAYERS is only guaranteed to be 256 on GLES 3.0.  Seven
# of PoB2's arrays exceed it (gem-icons_64_64_BC1 has 623), so they are split
# into chunks at build time rather than hoping the driver reports more.
MAX_LAYERS_PER_CHUNK = 256

# Anything at or above this edge length is a background/diffuse asset that is
# heavily downscaled on screen, so it can take the cheaper block size.
LARGE_EDGE = 1024

# Asset families that are only ever drawn as large, soft backdrops.  Their top
# mip is desktop-resolution art that no phone can show, so dropping it cuts
# both GPU residency and pack size by ~4x with no visible difference.
BACKDROP_FAMILIES = (
    "ascendancy-background",
    "group-background",
    "mastery-active-effect",
    "background",
)

# Families users inspect at or near 1:1 -- node and gem icons.  Never drop mips
# or soften the block size on these.
ICON_FAMILIES = (
    "skills",
    "skills-disabled",
    "gem-icons",
    "oils",
    "jewel-sockets",
    "legion",
)


def family_of(name: str) -> str:
    """`skills-disabled_128_128_BC1.dds.zst` -> `skills-disabled`."""
    return name.split("_")[0]


def is_backdrop(name: str) -> bool:
    fam = family_of(name)
    return fam in BACKDROP_FAMILIES or any(f in name.lower() for f in ("background", "effect"))


def is_icon(name: str) -> bool:
    return family_of(name) in ICON_FAMILIES


def mips_to_drop(info: "DdsInfo", name: str) -> int:
    """How many top mip levels to discard for this asset."""
    if is_icon(name):
        return 0
    if not is_backdrop(name):
        return 0
    # Drop until the largest edge is at most a phone-screen-sized 1024px.
    drop = 0
    edge = max(info.width, info.height)
    while edge > 1024 and drop < info.mips - 1:
        edge //= 2
        drop += 1
    return drop


@dataclass
class DdsInfo:
    """Parsed DDS/DX10 header."""

    width: int
    height: int
    mips: int
    layers: int
    dxgi: int
    data_offset: int

    @property
    def format_name(self) -> str:
        return DXGI_NAMES.get(self.dxgi, f"DXGI_{self.dxgi}")

    @property
    def is_bc1(self) -> bool:
        return self.dxgi in (DXGI_BC1_UNORM, DXGI_BC1_UNORM_SRGB)

    @property
    def is_bc7(self) -> bool:
        return self.dxgi in (DXGI_BC7_UNORM, DXGI_BC7_UNORM_SRGB)

    @property
    def is_rgba(self) -> bool:
        return self.dxgi in (DXGI_R8G8B8A8_UNORM, DXGI_R8G8B8A8_UNORM_SRGB)

    @property
    def bytes_per_block(self) -> int:
        return 8 if self.is_bc1 else 16


def parse_dds(data: bytes) -> DdsInfo:
    if data[:4] != DDS_MAGIC:
        raise ValueError("not a DDS file")
    # DDS_HEADER is 124 bytes after the 4-byte magic.
    size, flags, height, width, pitch, depth, mips = struct.unpack("<7I", data[4:32])
    fourcc = data[84:88]
    if fourcc != DXT10_FOURCC:
        raise ValueError(f"expected a DX10 header, got fourcc {fourcc!r}")
    dxgi, dim, misc, layers, alpha = struct.unpack("<5I", data[128:148])
    return DdsInfo(
        width=width,
        height=height,
        mips=max(1, mips),
        layers=max(1, layers),
        dxgi=dxgi,
        data_offset=148,
    )


def mip_dim(base: int, level: int) -> int:
    return max(1, base >> level)


def block_bytes(w: int, h: int, bytes_per_block: int, bw: int = 4, bh: int = 4) -> int:
    return ((w + bw - 1) // bw) * ((h + bh - 1) // bh) * bytes_per_block


def astc_bytes(w: int, h: int, bw: int, bh: int) -> int:
    # Every ASTC block is 128 bits regardless of footprint.
    return ((w + bw - 1) // bw) * ((h + bh - 1) // bh) * 16


def read_zst(path: Path) -> bytes:
    with path.open("rb") as fh:
        return zstandard.ZstdDecompressor().stream_reader(fh).read()


def read_zst_header(path: Path, n: int = 256) -> bytes:
    with path.open("rb") as fh:
        return zstandard.ZstdDecompressor().stream_reader(fh).read(n)


def pick_block_size(info: DdsInfo, name: str) -> tuple[int, int]:
    """Block footprint per asset class.

    These are measured, not guessed.  PSNR of a transcoded layer against the
    decoded BCn source, astcenc -thorough:

        asset             4x4     5x4     5x5     6x6     8x8
        skill icon 128   57.5    42.4    36.5    32.7    28.0
        gem icon 64      58.0    42.9    37.6      -       -
        mastery effect   58.0      -       -     51.1    48.1

    Icons fall off a cliff below 4x4 -- they are small, high-contrast, and have
    hard alpha edges, so there is no middle ground.  Smooth backdrops hold up
    all the way to 8x8, which is where the memory actually comes from.

    Note ASTC 4x4 is 1.0 byte/texel where BC1 is 0.5, so icon arrays get
    *larger*.  That is accepted: the icon arrays are a few MB, while the
    backdrops going BC7 1.0 -> ASTC 8x8 0.25 (plus a dropped mip) is what pays
    for the whole budget.
    """
    if is_icon(name):
        return (4, 4)
    if is_backdrop(name):
        return (8, 8)
    return (6, 6)


def pick_quality(name: str) -> str:
    """astcenc effort. Smooth content gains ~4 dB from -thorough; icons ~0.7."""
    return "fast" if is_icon(name) else "thorough"


def target_dims(info: DdsInfo, name: str) -> tuple[int, int, int]:
    """Return (width, height, dropped_mips) after policy and the GLES 3.0 clamp."""
    drop = mips_to_drop(info, name)
    w, h = mip_dim(info.width, drop), mip_dim(info.height, drop)
    # Clamp again in case an asset is huge but not classed as a backdrop.
    while w > MAX_DIM or h > MAX_DIM:
        w, h = max(1, w // 2), max(1, h // 2)
        drop += 1
    return w, h, drop


def chunking(layers: int, limit: int | None = None) -> tuple[int, int]:
    """Return (layers_per_chunk, chunk_count) honouring the GLES 3.0 floor.

    `limit` exists so tests can force the split path on a small asset -- only 7
    files in the repo naturally exceed 256 layers and they are the slowest ones
    to encode.
    """
    per = min(layers, limit or MAX_LAYERS_PER_CHUNK)
    return max(1, per), (layers + max(1, per) - 1) // max(1, per)


@dataclass
class AssetReport:
    path: Path
    name: str
    info: DdsInfo
    block: tuple[int, int]
    out_w: int
    out_h: int
    out_mips: int
    dropped: int
    chunks: int
    src_resident: int
    dst_resident: int

    @property
    def downscaled(self) -> bool:
        return (self.out_w, self.out_h) != (self.info.width, self.info.height)


def out_mip_count(w: int, h: int, available: int) -> int:
    n = 1
    while (mip_dim(w, n - 1) > 1 or mip_dim(h, n - 1) > 1) and n < available:
        n += 1
    return n


def analyze_dds(path: Path, root: Path) -> AssetReport:
    info = parse_dds(read_zst_header(path))
    name = path.name
    block = pick_block_size(info, name)
    out_w, out_h, dropped = target_dims(info, name)
    out_mips = out_mip_count(out_w, out_h, info.mips - dropped)
    _, chunks = chunking(info.layers)

    if info.is_rgba:
        src = sum(
            mip_dim(info.width, l) * mip_dim(info.height, l) * 4 for l in range(info.mips)
        ) * info.layers
    else:
        src = sum(
            block_bytes(mip_dim(info.width, l), mip_dim(info.height, l), info.bytes_per_block)
            for l in range(info.mips)
        ) * info.layers

    dst = sum(
        astc_bytes(mip_dim(out_w, l), mip_dim(out_h, l), *block) for l in range(out_mips)
    ) * info.layers

    return AssetReport(
        path=path,
        name=name,
        info=info,
        block=block,
        out_w=out_w,
        out_h=out_h,
        out_mips=out_mips,
        dropped=dropped,
        chunks=chunks,
        src_resident=src,
        dst_resident=dst,
    )


def analyze_png(path: Path) -> tuple[int, int, int, int]:
    """Return (width, height, rgba8_resident_with_mips, astc_6x6_resident)."""
    with path.open("rb") as fh:
        head = fh.read(26)
    w, h = struct.unpack(">II", head[16:24])
    src = 0
    dst = 0
    level = 0
    while True:
        mw, mh = mip_dim(w, level), mip_dim(h, level)
        src += mw * mh * 4
        dst += astc_bytes(mw, mh, 6, 6)
        if mw == 1 and mh == 1:
            break
        level += 1
    return w, h, src, dst


def human(n: int) -> str:
    return f"{n / 1048576:.1f} MB"


def cmd_analyze(args: argparse.Namespace) -> int:
    src_root = Path(args.src).resolve()
    groups: dict[str, dict[str, int]] = {}
    reports: list[AssetReport] = []

    for path in sorted(src_root.rglob("*.dds.zst")):
        try:
            rep = analyze_dds(path, src_root)
        except Exception as exc:  # a malformed asset should not kill the report
            print(f"  !! {path.relative_to(src_root)}: {exc}", file=sys.stderr)
            continue
        reports.append(rep)
        group = str(path.parent.relative_to(src_root))
        g = groups.setdefault(group, {"src": 0, "dst": 0, "n": 0})
        g["src"] += rep.src_resident
        g["dst"] += rep.dst_resident
        g["n"] += 1

    png_src = png_dst = png_n = 0
    png_groups: dict[str, dict[str, int]] = {}
    for path in sorted(src_root.rglob("*.png")):
        _, _, s, d = analyze_png(path)
        png_src += s
        png_dst += d
        png_n += 1
        group = str(path.parent.relative_to(src_root))
        g = png_groups.setdefault(group, {"src": 0, "dst": 0, "n": 0})
        g["src"] += s
        g["dst"] += d
        g["n"] += 1

    fmt_tally: dict[str, int] = {}
    for rep in reports:
        fmt_tally[rep.info.format_name] = fmt_tally.get(rep.info.format_name, 0) + 1

    print("=== source formats ===")
    for name, count in sorted(fmt_tally.items(), key=lambda kv: -kv[1]):
        print(f"  {name:24s} {count:4d} files")

    print("\n=== GPU residency by directory (compressed textures) ===")
    print(f"  {'directory':28s} {'files':>6s} {'BCn now':>12s} {'ASTC after':>12s} {'saved':>8s}")
    for group in sorted(groups):
        g = groups[group]
        pct = 100 * (1 - g["dst"] / g["src"]) if g["src"] else 0
        print(f"  {group:28s} {g['n']:6d} {human(g['src']):>12s} {human(g['dst']):>12s} {pct:7.0f}%")

    print("\n=== GPU residency by directory (PNG -> ASTC 6x6, with mips) ===")
    for group in sorted(png_groups):
        g = png_groups[group]
        pct = 100 * (1 - g["dst"] / g["src"]) if g["src"] else 0
        print(f"  {group:28s} {g['n']:6d} {human(g['src']):>12s} {human(g['dst']):>12s} {pct:7.0f}%")

    print("\n=== largest assets ===")
    for rep in sorted(reports, key=lambda r: -r.src_resident)[:10]:
        flag = f" [-{rep.dropped} mip]" if rep.dropped else ""
        print(
            f"  {rep.name:52s} {rep.info.width}x{rep.info.height}"
            f" x{rep.info.layers:<4d} {rep.info.format_name:14s}"
            f" {human(rep.src_resident):>10s} -> {human(rep.dst_resident):>9s}"
            f" ASTC{rep.block[0]}x{rep.block[1]}{flag}"
        )

    downscaled = [r for r in reports if r.downscaled]
    if downscaled:
        print("\n=== resolution reduced (backdrop policy + GLES 3.0 2048px floor) ===")
        for rep in sorted(downscaled, key=lambda r: -r.src_resident):
            print(
                f"  {rep.name:52s} {rep.info.width}x{rep.info.height}"
                f" -> {rep.out_w}x{rep.out_h}  (-{rep.dropped} mip)"
            )

    chunked = [r for r in reports if r.chunks > 1]
    if chunked:
        print(f"\n=== split into chunks (GLES 3.0 guarantees only {MAX_LAYERS_PER_CHUNK} layers) ===")
        for rep in sorted(chunked, key=lambda r: -r.info.layers):
            print(
                f"  {rep.name:52s} {rep.info.layers:4d} layers -> {rep.chunks} x "
                f"{MAX_LAYERS_PER_CHUNK}"
            )

    # The number that actually decides the port: one tree version resident at once.
    print("\n=== per-tree-version totals (only one is resident at a time) ===")
    for group in sorted(set(groups) | set(png_groups)):
        if "TreeData" not in group:
            continue
        s = groups.get(group, {}).get("src", 0) + png_groups.get(group, {}).get("src", 0)
        d = groups.get(group, {}).get("dst", 0) + png_groups.get(group, {}).get("dst", 0)
        if not s:
            continue
        print(f"  {group:28s} {human(s):>12s} -> {human(d):>12s}")

    total_src = sum(g["src"] for g in groups.values()) + png_src
    total_dst = sum(g["dst"] for g in groups.values()) + png_dst
    print(f"\n  {'ALL ASSETS':28s} {human(total_src):>12s} -> {human(total_dst):>12s}")

    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {
                    "formats": fmt_tally,
                    "dds": {k: v for k, v in groups.items()},
                    "png": {k: v for k, v in png_groups.items()},
                    "total_src": total_src,
                    "total_dst": total_dst,
                },
                indent=2,
            )
        )
        print(f"\nwrote {args.json}")
    return 0


def decode_surface(raw: bytes, w: int, h: int, info: DdsInfo) -> bytes:
    """Decode one BCn surface to RGBA bytes."""
    import texture2ddecoder

    if info.is_bc1:
        bgra = texture2ddecoder.decode_bc1(raw, w, h)
    elif info.is_bc7:
        bgra = texture2ddecoder.decode_bc7(raw, w, h)
    else:
        raise ValueError(f"cannot decode {info.format_name}")
    # texture2ddecoder emits BGRA; swap to RGBA.
    b = bytearray(bgra)
    b[0::4], b[2::4] = b[2::4], b[0::4]
    return bytes(b)


def encode_astc(rgba: bytes, w: int, h: int, block: tuple[int, int], astcenc: str,
                quality: str, tmp: Path) -> bytes:
    """Encode one RGBA surface to raw ASTC blocks via the astcenc CLI."""
    from PIL import Image

    src = tmp / "in.png"
    dst = tmp / "out.astc"
    Image.frombytes("RGBA", (w, h), rgba).save(src)
    subprocess.run(
        [astcenc, "-cl", str(src), str(dst), f"{block[0]}x{block[1]}", f"-{quality}", "-silent"],
        check=True,
        capture_output=True,
    )
    payload = dst.read_bytes()
    # astcenc's .astc container is a 16-byte header followed by raw blocks.
    return payload[16:]


def transcode_one(path: Path, out_path: Path, astcenc: str, quality: str,
                  max_layers: int | None, layers_per_chunk: int | None = None) -> dict:
    from PIL import Image

    data = read_zst(path)
    info = parse_dds(data)
    if info.is_rgba:
        raise ValueError("RGBA arrays are passed through unchanged")

    block = pick_block_size(info, path.name)
    if quality == "auto":
        quality = pick_quality(path.name)
    out_w, out_h, dropped = target_dims(info, path.name)
    layers = info.layers if max_layers is None else min(info.layers, max_layers)
    out_mips = out_mip_count(out_w, out_h, info.mips - dropped)
    per_chunk, chunks = chunking(layers, layers_per_chunk)

    # DDS array layout is layer-major: for each layer, for each mip.
    offsets: list[list[tuple[int, int]]] = []
    cursor = info.data_offset
    for _ in range(info.layers):
        per_layer = []
        for level in range(info.mips):
            w, h = mip_dim(info.width, level), mip_dim(info.height, level)
            n = block_bytes(w, h, info.bytes_per_block)
            per_layer.append((cursor, n))
            cursor += n
        offsets.append(per_layer)

    level_sizes = [astc_bytes(mip_dim(out_w, l), mip_dim(out_h, l), *block) for l in range(out_mips)]

    # Payload is chunk-major then mip-major: one glTexStorage3D per chunk, then
    # one glCompressedTexSubImage3D per (chunk, level).
    body = bytearray()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for chunk in range(chunks):
            lo = chunk * per_chunk
            hi = min(lo + per_chunk, layers)
            for level in range(out_mips):
                src_level = level + dropped
                tw, th = mip_dim(out_w, level), mip_dim(out_h, level)
                for layer in range(lo, hi):
                    off, n = offsets[layer][min(src_level, info.mips - 1)]
                    sl = min(src_level, info.mips - 1)
                    sw, sh = mip_dim(info.width, sl), mip_dim(info.height, sl)
                    rgba = decode_surface(data[off : off + n], sw, sh, info)
                    if (sw, sh) != (tw, th):
                        rgba = (
                            Image.frombytes("RGBA", (sw, sh), rgba)
                            .resize((tw, th), Image.LANCZOS)
                            .tobytes()
                        )
                    body += encode_astc(rgba, tw, th, block, astcenc, quality, tmp)

    header = struct.pack(
        "<4sHHIIIIII",
        b"PBAT",
        2,
        GL_ASTC[block],
        out_w,
        out_h,
        out_mips,
        layers,
        per_chunk,
        chunks,
    )
    index = b"".join(struct.pack("<I", s) for s in level_sizes)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(zstandard.ZstdCompressor(level=19).compress(header + index + bytes(body)))

    return {
        "name": path.name,
        "src_format": info.format_name,
        "dims": f"{info.width}x{info.height}",
        "out_dims": f"{out_w}x{out_h}",
        "layers": layers,
        "chunks": chunks,
        "dropped_mips": dropped,
        "block": f"{block[0]}x{block[1]}",
        "resident": sum(level_sizes) * layers,
        "file_bytes": out_path.stat().st_size,
    }


def cmd_transcode(args: argparse.Namespace) -> int:
    astcenc = args.astcenc or shutil.which("astcenc")
    if not astcenc:
        sys.exit("astcenc not found; pass --astcenc /path/to/astcenc")

    src_root = Path(args.src).resolve()
    out_root = Path(args.out).resolve()
    paths = sorted(src_root.rglob("*.dds.zst"))
    if args.only:
        paths = [p for p in paths if args.only in p.name]
    if args.limit:
        paths = paths[: args.limit]

    results = []
    for i, path in enumerate(paths, 1):
        rel = path.relative_to(src_root)
        out_path = out_root / rel.with_suffix("").with_suffix(".pbat.zst")
        print(f"[{i}/{len(paths)}] {rel}", flush=True)
        try:
            res = transcode_one(path, out_path, astcenc, args.quality, args.max_layers,
                                args.layers_per_chunk)
        except Exception as exc:
            print(f"    !! {exc}", file=sys.stderr)
            continue
        results.append(res)
        print(
            f"    {res['src_format']} {res['dims']} x{res['layers']}"
            f" -> ASTC{res['block']} {res['out_dims']}"
            f"  resident {human(res['resident'])}  file {human(res['file_bytes'])}"
        )

    if results:
        print(f"\ntranscoded {len(results)} assets")
        print(f"  resident total : {human(sum(r['resident'] for r in results))}")
        print(f"  on-disk total  : {human(sum(r['file_bytes'] for r in results))}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="report residency before/after, no astcenc needed")
    a.add_argument("--src", default="src", help="PoB2 src/ directory")
    a.add_argument("--json", help="also write the report as JSON")
    a.set_defaults(func=cmd_analyze)

    t = sub.add_parser("transcode", help="convert BCn arrays to ASTC .pbat.zst")
    t.add_argument("--src", default="src")
    t.add_argument("--out", required=True)
    t.add_argument("--astcenc", help="path to the astcenc binary")
    t.add_argument("--quality", default="auto",
                   choices=["auto", "fastest", "fast", "medium", "thorough", "exhaustive"],
                   help="'auto' picks per asset class (see pick_quality)")
    t.add_argument("--limit", type=int, help="only convert the first N assets")
    t.add_argument("--only", help="only convert assets whose name contains this")
    t.add_argument("--max-layers", type=int, help="cap array layers (for quick validation)")
    t.add_argument("--layers-per-chunk", type=int,
                   help="force a smaller chunk size to exercise the split path in tests")
    t.set_defaults(func=cmd_transcode)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
