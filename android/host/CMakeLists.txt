# SimpleGraphicES -- the Android replacement for PoB2's Windows C++ host.
#
# The desktop host (runtime/SimpleGraphic.dll) is already a GLES 3.0 renderer running
# through ANGLE, so this is a port rather than a rewrite: drop ANGLE and talk to
# EGL/GLES directly. The Lua application in src/ is unmodified; this library only has
# to provide the ~60 globals enumerated by src/HeadlessWrapper.lua:9-183.
#
# Referenced by android/app/build.gradle.kts via externalNativeBuild.

cmake_minimum_required(VERSION 3.22.1)
project(sges CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

set(SGES_THIRD_PARTY "${CMAKE_CURRENT_SOURCE_DIR}/../third_party")

# ---------------------------------------------------------------------------
# Vendored dependencies
#
# These are git submodules, built from source rather than pulled with
# FetchContent: release builds need to be reproducible and CI needs to work
# without reaching out to the network mid-build.
#
# Only zstd is wired up so far -- it is all the texture loader needs. LuaJIT,
# curl+BoringSSL, luautf8 and luasocket follow as their consumers land. LuaJIT in
# particular has no CMake build and cross-compiling it needs a host-arch buildvm
# built first, so it will arrive as an ExternalProject_Add.
# ---------------------------------------------------------------------------

set(SGES_HAVE_ZSTD OFF)
if(EXISTS "${SGES_THIRD_PARTY}/zstd/lib/zstd.h")
	set(SGES_HAVE_ZSTD ON)
	set(ZSTD_BUILD_PROGRAMS OFF CACHE BOOL "" FORCE)
	set(ZSTD_BUILD_SHARED OFF CACHE BOOL "" FORCE)
	set(ZSTD_BUILD_STATIC ON CACHE BOOL "" FORCE)
	set(ZSTD_LEGACY_SUPPORT OFF CACHE BOOL "" FORCE)
	add_subdirectory("${SGES_THIRD_PARTY}/zstd/build/cmake" zstd EXCLUDE_FROM_ALL)
else()
	message(WARNING
		"third_party/zstd not present -- building without texture decompression. "
		"Run: git submodule update --init android/third_party/zstd")
endif()

# ---------------------------------------------------------------------------
# The host library
# ---------------------------------------------------------------------------

add_library(sges SHARED
	src/render/PbatTexture.cpp
)

target_include_directories(sges PUBLIC include)

target_compile_options(sges PRIVATE
	-Wall -Wextra -Wpedantic
	$<$<CONFIG:Release>:-O2 -ffunction-sections -fdata-sections>
)

# Deterministic object paths, so a release build does not embed the checkout
# location. Part of getting toward reproducible APKs (see android/README.md).
target_compile_options(sges PRIVATE
	-ffile-prefix-map=${CMAKE_CURRENT_SOURCE_DIR}=.
	-no-canonical-prefixes
)

target_link_libraries(sges PRIVATE
	android
	log
	EGL
	GLESv3
)

if(SGES_HAVE_ZSTD)
	target_compile_definitions(sges PRIVATE SG_WITH_ZSTD)
	target_link_libraries(sges PRIVATE libzstd_static)
endif()

# Strip unreferenced sections; the APK carries this for every supported ABI.
target_link_options(sges PRIVATE
	$<$<CONFIG:Release>:-Wl,--gc-sections>
)
