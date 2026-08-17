// Reader for the PBAT container produced by android/tools/transcode_assets.py.
//
// PoB2's desktop art is zstd-compressed DDS texture arrays in BC7/BC1, neither of
// which is dependable on Android GPUs. The build-time transcoder rewrites them as
// ASTC LDR in this container; this is the runtime half of that contract.
//
// The header is deliberately readable without decompressing the payload, so
// imageHandle:ImageSize() can answer immediately on the Lua thread while the
// pixels are still being decoded on a worker. Upstream already tolerates that:
// PassiveTreeView.lua:1330-1335 re-queries ImageSize() while width == 0.
//
// Layout is documented in transcode_assets.py; keep the two in sync.

#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace sg {

// GL internal formats we emit. Values match <GLES3/gl3.h> / the ASTC extension so
// the header field can be handed straight to glCompressedTexImage3D.
enum : uint32_t {
	kAstc4x4 = 0x93B0,
	kAstc5x5 = 0x93B2,
	kAstc6x6 = 0x93B4,
	kAstc8x8 = 0x93B7,
};

struct PbatHeader {
	uint32_t glInternalFormat = 0;
	uint32_t width = 0;
	uint32_t height = 0;
	uint32_t mipLevels = 0;
	uint32_t arrayLayers = 0;
	// GLES 3.0 only guarantees GL_MAX_ARRAY_TEXTURE_LAYERS == 256, and seven of
	// PoB2's arrays exceed it (gem-icons_64_64_BC1 has 623). The transcoder splits
	// them so the runtime never has to care what the driver reports.
	uint32_t layersPerChunk = 0;
	uint32_t chunkCount = 0;
};

// A fully decompressed array texture, ready to upload.
class PbatTexture {
public:
	// Parses `bytes`, which must be the *decompressed* container. Returns false and
	// sets `error` if the data is not a well-formed PBAT.
	bool parse(const uint8_t* bytes, size_t size, std::string* error);

	// Convenience: zstd-decompress a whole .pbat.zst then parse. Implemented in
	// PbatTexture.cpp against libzstd.
	bool loadFile(const std::string& path, std::string* error);

	const PbatHeader& header() const { return header_; }
	bool valid() const { return valid_; }

	// Number of layers actually present in `chunk` -- the last chunk is short
	// whenever arrayLayers is not a multiple of layersPerChunk.
	uint32_t layersInChunk(uint32_t chunk) const;

	// Byte length of one layer's blocks at `mip`.
	uint32_t levelSize(uint32_t mip) const;

	// Pointer to the tightly packed blocks for every layer of (chunk, mip) --
	// i.e. exactly what one glCompressedTexSubImage3D call wants, with
	// depth = layersInChunk(chunk). Returns nullptr if out of range.
	const uint8_t* levelData(uint32_t chunk, uint32_t mip) const;

	// Total bytes this texture will occupy on the GPU.
	size_t residentBytes() const;

	// Maps a logical stackIdx (the trailing DrawImage argument, see
	// src/Classes/PassiveTreeView.lua:1342) onto its chunk and slice.
	void resolveLayer(uint32_t stackIdx, uint32_t* chunk, uint32_t* slice) const;

	static uint32_t mipDim(uint32_t base, uint32_t level);

private:
	PbatHeader header_{};
	std::vector<uint32_t> levelSizes_;
	std::vector<uint8_t> payload_;
	bool valid_ = false;
};

}  // namespace sg
