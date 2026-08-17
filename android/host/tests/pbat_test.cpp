// Contract test between the Python transcoder and the C++ loader.
//
// The container format is written by android/tools/transcode_assets.py and read by
// PbatTexture. Those are two different languages in two different repos-worth of
// tooling, so the layout is exactly the sort of thing that drifts silently and then
// renders garbage on a device. This test runs the real reader against real
// transcoded assets and checks the derived geometry independently.
//
// Build and run:
//   android/host/tests/run_tests.sh <dir-with-.pbat.zst-files>
//
// Deliberately no gtest dependency -- this must be runnable on any machine with a
// C++ compiler and libzstd.

#include "sg/PbatTexture.h"

#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace {

int g_failures = 0;
int g_checks = 0;

void check(bool cond, const std::string& what) {
	++g_checks;
	if (!cond) {
		++g_failures;
		std::printf("  FAIL  %s\n", what.c_str());
	}
}

// Independent re-derivation of the ASTC block math, so a bug in the loader's
// arithmetic is not validated by the same arithmetic.
uint32_t astcBytes(uint32_t w, uint32_t h, uint32_t bx, uint32_t by) {
	return ((w + bx - 1) / bx) * ((h + by - 1) / by) * 16u;
}

bool blockFor(uint32_t glFormat, uint32_t* bx, uint32_t* by) {
	switch (glFormat) {
		case sg::kAstc4x4: *bx = 4; *by = 4; return true;
		case sg::kAstc5x5: *bx = 5; *by = 5; return true;
		case sg::kAstc6x6: *bx = 6; *by = 6; return true;
		case sg::kAstc8x8: *bx = 8; *by = 8; return true;
		default: return false;
	}
}

void testFile(const std::string& path) {
	std::printf("%s\n", path.c_str());

	sg::PbatTexture tex;
	std::string err;
	if (!tex.loadFile(path, &err)) {
		++g_failures;
		std::printf("  FAIL  load: %s\n", err.c_str());
		return;
	}

	const sg::PbatHeader& h = tex.header();
	uint32_t bx = 0, by = 0;
	check(blockFor(h.glInternalFormat, &bx, &by), "glInternalFormat is a known ASTC format");
	if (!bx) return;

	std::printf("  %ux%u  mips=%u  layers=%u  chunks=%u (<=%u each)  ASTC %ux%u  resident=%.2f MB\n",
	            h.width, h.height, h.mipLevels, h.arrayLayers, h.chunkCount,
	            h.layersPerChunk, bx, by, tex.residentBytes() / 1048576.0);

	// 1. Every mip's declared size must equal the ASTC block math for that mip.
	for (uint32_t m = 0; m < h.mipLevels; ++m) {
		const uint32_t w = sg::PbatTexture::mipDim(h.width, m);
		const uint32_t hh = sg::PbatTexture::mipDim(h.height, m);
		const uint32_t expect = astcBytes(w, hh, bx, by);
		check(tex.levelSize(m) == expect,
		      "mip " + std::to_string(m) + " size " + std::to_string(tex.levelSize(m)) +
		          " == expected " + std::to_string(expect));
	}

	// 2. The chunk layer counts must sum to the total layer count exactly.
	uint32_t summed = 0;
	for (uint32_t c = 0; c < h.chunkCount; ++c) {
		const uint32_t n = tex.layersInChunk(c);
		check(n > 0 && n <= h.layersPerChunk, "chunk " + std::to_string(c) + " layer count in range");
		summed += n;
	}
	check(summed == h.arrayLayers, "chunk layer counts sum to arrayLayers");

	// 3. No chunk may exceed the GLES 3.0 guaranteed GL_MAX_ARRAY_TEXTURE_LAYERS.
	check(h.layersPerChunk <= 256, "layersPerChunk within the GLES 3.0 guaranteed 256");

	// 4. Every (chunk, mip) must resolve to an in-bounds pointer, and the last one
	//    must end exactly at the end of the payload.
	const uint8_t* first = tex.levelData(0, 0);
	check(first != nullptr, "first level resolves");
	const uint8_t* last = tex.levelData(h.chunkCount - 1, h.mipLevels - 1);
	check(last != nullptr, "last level resolves");
	if (first && last) {
		const size_t span = static_cast<size_t>(last - first) +
		                    size_t(tex.levelSize(h.mipLevels - 1)) *
		                        tex.layersInChunk(h.chunkCount - 1);
		check(span == tex.residentBytes(),
		      "last level ends exactly at payload end (" + std::to_string(span) + " vs " +
		          std::to_string(tex.residentBytes()) + ")");
	}

	// 5. stackIdx -> (chunk, slice) must be a bijection over the layer range, and
	//    must agree with the chunk each index lands in.
	for (uint32_t i = 0; i < h.arrayLayers; ++i) {
		uint32_t c = 0, s = 0;
		tex.resolveLayer(i, &c, &s);
		if (c >= h.chunkCount || s >= tex.layersInChunk(c)) {
			check(false, "stackIdx " + std::to_string(i) + " resolves inside a real chunk");
			break;
		}
		if (c * h.layersPerChunk + s != i) {
			check(false, "stackIdx " + std::to_string(i) + " round-trips");
			break;
		}
	}
	check(true, "all stackIdx values resolve and round-trip");
}

void testRejectsGarbage() {
	std::printf("negative cases\n");
	sg::PbatTexture tex;
	std::string err;

	check(!tex.parse(nullptr, 0, &err), "rejects null");
	const uint8_t tooShort[8] = {'P', 'B', 'A', 'T', 2, 0, 0, 0};
	check(!tex.parse(tooShort, sizeof(tooShort), &err), "rejects truncated header");

	std::vector<uint8_t> badMagic(64, 0);
	std::memcpy(badMagic.data(), "XXXX", 4);
	check(!tex.parse(badMagic.data(), badMagic.size(), &err), "rejects bad magic");

	// Well-formed magic and version but a payload that disagrees with the index.
	std::vector<uint8_t> wrongSize(32 + 4, 0);
	std::memcpy(wrongSize.data(), "PBAT", 4);
	const uint16_t v = 2, fmt = sg::kAstc6x6;
	std::memcpy(wrongSize.data() + 4, &v, 2);
	std::memcpy(wrongSize.data() + 6, &fmt, 2);
	const uint32_t one = 1, w = 64;
	std::memcpy(wrongSize.data() + 8, &w, 4);    // width
	std::memcpy(wrongSize.data() + 12, &w, 4);   // height
	std::memcpy(wrongSize.data() + 16, &one, 4); // mips
	std::memcpy(wrongSize.data() + 20, &one, 4); // layers
	std::memcpy(wrongSize.data() + 24, &one, 4); // layersPerChunk
	std::memcpy(wrongSize.data() + 28, &one, 4); // chunkCount
	const uint32_t claimed = 9999;
	std::memcpy(wrongSize.data() + 32, &claimed, 4);
	check(!tex.parse(wrongSize.data(), wrongSize.size(), &err),
	      "rejects payload/index size mismatch");
}

}  // namespace

int main(int argc, char** argv) {
	if (argc < 2) {
		std::fprintf(stderr, "usage: %s <file.pbat.zst> [more...]\n", argv[0]);
		return 2;
	}

	testRejectsGarbage();
	for (int i = 1; i < argc; ++i) testFile(argv[i]);

	std::printf("\n%d checks, %d failures\n", g_checks, g_failures);
	return g_failures == 0 ? 0 : 1;
}
