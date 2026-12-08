// UnrealToolkit: the running editor's config and console variables, for `ue.py config --live`. Python:
// unreal.UETKConfigLibrary (used by uetk/config.py).
#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UETKConfigLibrary.generated.h"

/**
 * What the ini files on disk can't say: the values the editor loaded (GConfig), which priority last set a console
 * variable, and which ini a settings class reads. Python has no access to GConfig or a variable's flags. Every function
 * returns JSON text: {"ok": true, ...} or {"ok": false, "error"}.
 */
UCLASS()
class UETKEDITOR_API UUETKConfigLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * A key's values in the editor's loaded config of one ini type ("Engine", "Game", "Input", ...):
	 *   {"type", "file": the combined file's name, "found": the type is loaded, "values": [...]}
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Config")
	static FString GetConfigValues(const FString& Type, const FString& Section, const FString& Key);

	/**
	 * A console variable now: {"exists", "value", "set_by": the priority that last set it ("Scalability",
	 * "ProjectSetting", "SystemSettingsIni", "DeviceProfile", "Console", ...), "read_only": only startup values apply}.
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Config")
	static FString DescribeConsoleVariable(const FString& Name);

	/**
	 * Which ini a class's config properties live in, for a section named after it ("/Script/Engine.RendererSettings"):
	 *   {"exists", "class_config": "Engine"|"Game"|..., "default_config": saved to Default<Type>.ini, "per_object"}
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Config")
	static FString DescribeConfigClass(const FString& Section);
};
