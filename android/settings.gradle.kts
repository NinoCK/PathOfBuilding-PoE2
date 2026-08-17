pluginManagement {
	repositories {
		google {
			content {
				includeGroupByRegex("com\\.android.*")
				includeGroupByRegex("com\\.google.*")
				includeGroupByRegex("androidx.*")
			}
		}
		mavenCentral()
		gradlePluginPortal()
	}
}

dependencyResolutionManagement {
	repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
	repositories {
		google()
		mavenCentral()
	}
}

rootProject.name = "PathOfBuilding-PoE2"

include(":app")

// Play Asset Delivery packs. The latest tree installs with the app; older tree
// versions download on demand the first time a build referencing them is opened.
// See android/app/src/main/kotlin/.../assets/AssetSource.kt.
include(":packs:treedata_0_5")
include(":packs:treedata_0_4")
include(":packs:treedata_0_3")
include(":packs:treedata_0_2")
include(":packs:treedata_0_1")
