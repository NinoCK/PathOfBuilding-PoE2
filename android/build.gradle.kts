// Root build file. Plugin versions come from gradle/libs.versions.toml and are
// pinned deliberately: reproducible release builds need a fixed toolchain.
plugins {
	alias(libs.plugins.android.application) apply false
	alias(libs.plugins.android.asset.pack) apply false
	alias(libs.plugins.kotlin.android) apply false
	alias(libs.plugins.kotlin.compose) apply false
}
