plugins {
	id("com.android.asset-pack")
}

// Older tree: fetched the first time a build referencing it is opened.
// The tree *structure* (tree.lua) always ships in game.zip, so the tree renders
// without art while this downloads rather than failing.
assetPack {
	packName.set("treedata_0_4")
	dynamicDelivery {
		deliveryType.set("on-demand")
	}
}
