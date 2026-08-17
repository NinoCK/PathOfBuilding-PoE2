import java.io.FileInputStream
import java.util.Properties

plugins {
	alias(libs.plugins.android.application)
	alias(libs.plugins.kotlin.android)
	alias(libs.plugins.kotlin.compose)
}

/**
 * Release signing.
 *
 * Nothing secret is ever stored in the repo. CI decodes a base64 keystore secret to
 * a temp file and exports these four variables; a local developer build without them
 * silently falls back to the debug key.
 *
 * The same certificate is used for the Play upload and the GitHub APK on purpose, so
 * a user can move between the two channels without uninstalling. See android/SIGNING.md.
 */
val releaseKeystore: String? = System.getenv("POB_KEYSTORE")
val hasReleaseSigning = !releaseKeystore.isNullOrBlank() && file(releaseKeystore).exists()

android {
	namespace = "dev.pob2.android"
	compileSdk = 35
	ndkVersion = "27.2.12479018"

	defaultConfig {
		applicationId = "dev.pob2.android"
		minSdk = 26
		targetSdk = 35
		versionCode = 1
		versionName = "0.23.1"

		// arm64 only. Play has required 64-bit since 2019, LuaJIT's arm64 GC64 mode
		// is a different allocator path from armeabi-v7a's, and a 1.4M-line calc
		// engine has no business on a 32-bit phone. x86_64 is added for the emulator
		// in the debug variant below.
		ndk { abiFilters += "arm64-v8a" }

		externalNativeBuild {
			cmake {
				arguments += listOf(
					"-DANDROID_STL=c++_static",
					"-DANDROID_ARM_NEON=ON",
				)
				cppFlags += listOf("-std=c++20", "-fno-exceptions", "-fno-rtti")
			}
		}

		testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
	}

	signingConfigs {
		if (hasReleaseSigning) {
			create("release") {
				storeFile = file(releaseKeystore!!)
				storePassword = System.getenv("POB_KEYSTORE_PASSWORD")
				keyAlias = System.getenv("POB_KEY_ALIAS")
				keyPassword = System.getenv("POB_KEY_PASSWORD")
				// minSdk 26, so the v1 JAR signature buys nothing and only slows installs.
				enableV1Signing = false
				enableV2Signing = true
				enableV3Signing = true // allows key rotation later
				enableV4Signing = true // adb incremental install
			}
		}
	}

	buildTypes {
		debug {
			ndk { abiFilters += "x86_64" }
			isJniDebuggable = true
		}
		release {
			isMinifyEnabled = true
			isShrinkResources = true
			proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
			if (hasReleaseSigning) {
				signingConfig = signingConfigs.getByName("release")
			}
		}
	}

	// Two delivery channels from one codebase. `play` uses Play Asset Delivery for
	// tree art; `github` bundles the latest tree in the APK and pulls older versions
	// from the GitHub Release with a pinned SHA-256.
	flavorDimensions += "distribution"
	productFlavors {
		create("play") { dimension = "distribution" }
		create("github") { dimension = "distribution" }
	}

	assetPacks += setOf(
		":packs:treedata_0_5",
		":packs:treedata_0_4",
		":packs:treedata_0_3",
		":packs:treedata_0_2",
		":packs:treedata_0_1",
	)

	androidResources {
		// game.zip is extracted at first run and the textures are mmap'd directly;
		// compressing them in the APK would only cost CPU twice.
		noCompress += listOf("zip", "pbat", "zst", "tga", "tgf")
	}

	externalNativeBuild {
		cmake {
			path = file("../host/CMakeLists.txt")
			version = "3.22.1"
		}
	}

	buildFeatures {
		compose = true
		buildConfig = true
	}

	compileOptions {
		sourceCompatibility = JavaVersion.VERSION_17
		targetCompatibility = JavaVersion.VERSION_17
	}
	kotlinOptions { jvmTarget = "17" }

	packaging {
		resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
	}
}

dependencies {
	implementation(libs.androidx.core.ktx)
	implementation(libs.androidx.activity.compose)
	implementation(platform(libs.androidx.compose.bom))
	implementation(libs.androidx.compose.ui)
	implementation(libs.androidx.compose.material3)
	implementation(libs.androidx.compose.ui.tooling.preview)
	implementation(libs.androidx.browser)
	implementation(libs.androidx.security.crypto)
	"playImplementation"(libs.play.asset.delivery)

	testImplementation(libs.junit)
	androidTestImplementation(libs.androidx.junit)
	androidTestImplementation(libs.androidx.espresso.core)
}

/**
 * Stage the upstream Lua application into the APK.
 *
 * The repo's `src/` is never modified or duplicated in git; it is copied at build
 * time into a single uncompressed `game.zip` that the app extracts to
 * `filesDir/game` on first run. That matters because the Lua uses hundreds of
 * relative `io.open`/`loadfile` paths and writes back to several of them, so it
 * needs a real writable POSIX directory -- an AAssetManager-backed view would not
 * work without patching upstream.
 *
 * Exclusions mirror manifest.cfg's `[program]` section plus the Android-specific
 * ones (the updater and the GGPK exporter are dead weight here).
 */
val gameAssetsDir = layout.buildDirectory.dir("generated/gameAssets")

val stageGameFiles by tasks.registering(Zip::class) {
	archiveFileName.set("game.zip")
	destinationDirectory.set(gameAssetsDir)
	// Store, don't deflate: the APK entry is already noCompress and the app
	// extracts this on a cold start where CPU is the scarce resource.
	entryCompression = ZipEntryCompression.STORED

	// Fail loudly rather than shipping an APK with no application in it. An empty
	// copy spec here would produce a valid but useless build.
	doLast {
		val zip = destinationDirectory.get().file("game.zip").asFile
		require(zip.exists() && zip.length() > 1_000_000) {
			"stageGameFiles produced ${zip.length()} bytes at $zip -- the copy spec " +
				"matched nothing. Check the paths are relative to ${rootProject.projectDir}."
		}
	}

	from(rootProject.file("../src")) {
		into("")
		exclude(
			"Export/**",          // GGPK tooling; only io.popen/os.execute user
			"TreeData/**",        // ships as asset packs instead
			"Builds/**",
			"HeadlessWrapper.lua",
			"LaunchInstall.lua",  // desktop installer bootstrap
			"UpdateCheck.lua",    // self-updater: replaced by store updates
			"UpdateApply.lua",
			"Settings.xml",
			"poe_api_response.json",
			"**/*.bin",           // timeless jewel LUTs are generated on demand
		)
	}
	from(rootProject.file("../runtime/lua")) { into("lua") }
	// Only the three families the Lua actually asks for (VAR / VAR BOLD / FIXED).
	from(rootProject.file("../runtime/SimpleGraphic/Fonts")) {
		into("Fonts")
		include("Liberation Sans.*", "Liberation Sans Bold.*", "Bitstream Vera Sans Mono.*")
	}
	from(rootProject.file("..")) {
		include("help.txt", "changelog.txt", "manifest.xml", "LICENSE.md")
	}
	// tree.lua per version is small (~2.4 MB) and must always be present: the
	// structure of every tree ships, only the art is delivered on demand.
	from(rootProject.file("../src/TreeData")) {
		into("TreeData")
		include("*/tree.lua", "legion/**")
	}
}

/*
 * Wire the staged payload into the APK's assets.
 *
 * Done explicitly rather than through `addGeneratedSourceDirectory`: that API owns
 * the task's output location, so setting `destinationDirectory` above and also
 * handing the task to AGP left the Zip writing to one directory while the asset
 * merge read another. The result built cleanly and produced an APK with no
 * application inside it, which is exactly the kind of silent failure the CI
 * payload check now guards against.
 *
 * A plain `layout.buildDirectory` provider carries no task dependency, so the
 * merge tasks are wired to the producer by hand. Matching on name avoids
 * depending on AGP's internal task classes.
 */
android {
	sourceSets.getByName("main").assets.srcDir(gameAssetsDir)
}

tasks.matching { it.name.matches(Regex("merge.*Assets")) }.configureEach {
	dependsOn(stageGameFiles)
}
