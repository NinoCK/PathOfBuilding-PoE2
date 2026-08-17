plugins {
	id("com.android.asset-pack")
}

// Latest tree: installs with the app so the common case needs no download.
assetPack {
	packName.set("treedata_0_5")
	dynamicDelivery {
		deliveryType.set("install-time")
	}
}
