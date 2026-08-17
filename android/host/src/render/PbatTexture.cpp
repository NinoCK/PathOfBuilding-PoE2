#include "sg/PbatTexture.h"

#include <cstdio>
#include <cstring>

#if defined(SG_WITH_ZSTD)
#include <zstd.h>
#endif

namespace sg {
namespace {

constexpr uint32_t kMagic = 0x54414250;  // 'PBAT' little-endian
constexpr uint16_t kVersion = 2;
constexpr size_t kHeaderBytes = 32;

// Guard rails so a corrupt or hostile file cannot make us allocate wildly.
constexpr uint32_t kMaxDim = 16384;
constexpr uint32_t kMaxMips = 16;
constexpr uint32_t kMaxLayers = 4096;

uint32_t readU32(const uint8_t* p) {
	uint32_t v;
	std::memcpy(&v, p, sizeof(v));
	return v;
}

uint16_t readU16(const uint8_t* p) {
	uint16_t v;
	std::memcpy(&v, p, sizeof(v));
	return v;
}

bool fail(std::string* error, const char* msg) {
	if (error) *error = msg;
	return false;
}

}  // namespace

uint32_t PbatTexture::mipDim(uint32_t base, uint32_t level) {
	uint32_t d = base >> level;
	return d ? d : 1u;
}

bool PbatTexture::parse(const uint8_t* bytes, size_t size, std::string* error) {
	valid_ = false;
	if (!bytes || size < kHeaderBytes) return fail(error, "truncated: shorter than a PBAT header");
	if (readU32(bytes) != kMagic) return fail(error, "bad magic: not a PBAT container");

	const uint16_t version = readU16(bytes + 4);
	if (version != kVersion) return fail(error, "unsupported PBAT version");

	PbatHeader h;
	h.glInternalFormat = readU16(bytes + 6);
	h.width = readU32(bytes + 8);
	h.height = readU32(bytes + 12);
	h.mipLevels = readU32(bytes + 16);
	h.arrayLayers = readU32(bytes + 20);
	h.layersPerChunk = readU32(bytes + 24);
	h.chunkCount = readU32(bytes + 28);

	if (h.width == 0 || h.height == 0 || h.width > kMaxDim || h.height > kMaxDim)
		return fail(error, "implausible dimensions");
	if (h.mipLevels == 0 || h.mipLevels > kMaxMips) return fail(error, "implausible mip count");
	if (h.arrayLayers == 0 || h.arrayLayers > kMaxLayers) return fail(error, "implausible layer count");
	if (h.layersPerChunk == 0 || h.layersPerChunk > h.arrayLayers)
		return fail(error, "implausible layersPerChunk");

	const uint32_t expectedChunks =
		(h.arrayLayers + h.layersPerChunk - 1) / h.layersPerChunk;
	if (h.chunkCount != expectedChunks) return fail(error, "chunkCount disagrees with layer math");

	const size_t indexBytes = static_cast<size_t>(h.mipLevels) * sizeof(uint32_t);
	if (size < kHeaderBytes + indexBytes) return fail(error, "truncated: level index incomplete");

	std::vector<uint32_t> sizes(h.mipLevels);
	size_t perLayer = 0;
	for (uint32_t i = 0; i < h.mipLevels; ++i) {
		sizes[i] = readU32(bytes + kHeaderBytes + i * sizeof(uint32_t));
		if (sizes[i] == 0) return fail(error, "zero-length mip level");
		perLayer += sizes[i];
	}

	// The payload is chunk-major, then mip-major, then layer-within-chunk. Because
	// the last chunk may be short, total bytes is per-layer size times the true
	// layer count, not chunkCount * layersPerChunk.
	const size_t expectedPayload = perLayer * h.arrayLayers;
	const size_t offset = kHeaderBytes + indexBytes;
	if (size - offset != expectedPayload)
		return fail(error, "payload size disagrees with header and level index");

	header_ = h;
	levelSizes_ = std::move(sizes);
	payload_.assign(bytes + offset, bytes + size);
	valid_ = true;
	return true;
}

uint32_t PbatTexture::layersInChunk(uint32_t chunk) const {
	if (!valid_ || chunk >= header_.chunkCount) return 0;
	const uint32_t start = chunk * header_.layersPerChunk;
	const uint32_t remaining = header_.arrayLayers - start;
	return remaining < header_.layersPerChunk ? remaining : header_.layersPerChunk;
}

uint32_t PbatTexture::levelSize(uint32_t mip) const {
	if (!valid_ || mip >= levelSizes_.size()) return 0;
	return levelSizes_[mip];
}

const uint8_t* PbatTexture::levelData(uint32_t chunk, uint32_t mip) const {
	if (!valid_ || chunk >= header_.chunkCount || mip >= header_.mipLevels) return nullptr;

	size_t offset = 0;
	// Skip whole chunks. Each contributes its own layer count across all mips.
	for (uint32_t c = 0; c < chunk; ++c) {
		const size_t layers = layersInChunk(c);
		for (uint32_t m = 0; m < header_.mipLevels; ++m) offset += size_t(levelSizes_[m]) * layers;
	}
	// Skip earlier mips within this chunk.
	const size_t layers = layersInChunk(chunk);
	for (uint32_t m = 0; m < mip; ++m) offset += size_t(levelSizes_[m]) * layers;

	if (offset >= payload_.size()) return nullptr;
	return payload_.data() + offset;
}

size_t PbatTexture::residentBytes() const {
	if (!valid_) return 0;
	size_t perLayer = 0;
	for (uint32_t s : levelSizes_) perLayer += s;
	return perLayer * header_.arrayLayers;
}

void PbatTexture::resolveLayer(uint32_t stackIdx, uint32_t* chunk, uint32_t* slice) const {
	if (!valid_ || header_.layersPerChunk == 0) {
		if (chunk) *chunk = 0;
		if (slice) *slice = 0;
		return;
	}
	if (chunk) *chunk = stackIdx / header_.layersPerChunk;
	if (slice) *slice = stackIdx % header_.layersPerChunk;
}

bool PbatTexture::loadFile(const std::string& path, std::string* error) {
#if !defined(SG_WITH_ZSTD)
	(void)path;
	return fail(error, "built without zstd support");
#else
	std::FILE* f = std::fopen(path.c_str(), "rb");
	if (!f) return fail(error, "cannot open file");
	std::fseek(f, 0, SEEK_END);
	const long len = std::ftell(f);
	std::fseek(f, 0, SEEK_SET);
	if (len <= 0) {
		std::fclose(f);
		return fail(error, "empty file");
	}
	std::vector<uint8_t> compressed(static_cast<size_t>(len));
	const size_t got = std::fread(compressed.data(), 1, compressed.size(), f);
	std::fclose(f);
	if (got != compressed.size()) return fail(error, "short read");

	const unsigned long long raw =
		ZSTD_getFrameContentSize(compressed.data(), compressed.size());
	if (raw == ZSTD_CONTENTSIZE_ERROR) return fail(error, "not a zstd frame");
	if (raw == ZSTD_CONTENTSIZE_UNKNOWN) return fail(error, "zstd frame has no content size");

	std::vector<uint8_t> plain(static_cast<size_t>(raw));
	const size_t n = ZSTD_decompress(plain.data(), plain.size(), compressed.data(), compressed.size());
	if (ZSTD_isError(n)) return fail(error, ZSTD_getErrorName(n));

	return parse(plain.data(), n, error);
#endif
}

}  // namespace sg
