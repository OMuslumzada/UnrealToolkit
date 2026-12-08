using UnrealBuildTool;

public class UETKEditor : ModuleRules
{
	public UETKEditor(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(new string[]
		{
			"Core",
			"CoreUObject",
			"Engine",
			"ImageCore",
			"InputCore",
		});

		PrivateDependencyModuleNames.AddRange(new string[]
		{
			"AdvancedPreviewScene",
			"AssetRegistry",
			"AssetTools",
			"BlueprintGraph",
			"DataValidation",
			"Landscape",
			"Foliage",
			"GameplayTags",
			"Json",
			"RenderCore",
			"RHI",
			"Slate",
			"SlateCore",
			"UMG",
			"UMGEditor",
			"UnrealEd",
		});

		// Reached through its interface at run time (UETKTagsLibrary), so no link dependency on an editor module.
		PrivateIncludePathModuleNames.Add("GameplayTagsEditor");
	}
}
