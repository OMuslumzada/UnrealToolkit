// UnrealToolkit: gameplay tags in the running editor, for `ue.py tags`. Python: unreal.UETKTagsLibrary (used by
// uetk/tags.py).
#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UETKTagsLibrary.generated.h"

/**
 * The editor's gameplay tag tree and its asset references, and changes made through the editor's own tag functions
 * (the ones Project Settings uses), so the tree stays current. They report problems as editor toasts and in the log
 * (LogGameplayTags), never in a dialog. Every function returns JSON text: {"ok": true, ...} or {"ok": false, "error"}.
 */
UCLASS()
class UETKEDITOR_API UUETKTagsLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Every tag the editor knows, from every source (ini files, C++, tag tables), parents included:
	 *   {"tags": [{"tag", "comment", "sources": ["DefaultGameplayTags.ini", "Native", ...], "explicit", "restricted"}]}
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Tags")
	static FString ListTags();

	/** The packages that reference a tag, from the asset registry: {"tag", "exists", "packages": [...]} */
	UFUNCTION(BlueprintCallable, Category = "UETK|Tags")
	static FString TagReferencers(const FString& Tag);

	/** Adds a tag to DefaultGameplayTags.ini, or to Config/Tags/<Source> (made if missing). */
	UFUNCTION(BlueprintCallable, Category = "UETK|Tags")
	static FString AddTag(const FString& Tag, const FString& Comment, const FString& Source);

	/** Renames a tag (and its children), leaving a redirect, as Project Settings' Rename does. */
	UFUNCTION(BlueprintCallable, Category = "UETK|Tags")
	static FString RenameTag(const FString& OldTag, const FString& NewTag);

	/** Removes a tag from its ini file; the editor refuses while assets still reference it. */
	UFUNCTION(BlueprintCallable, Category = "UETK|Tags")
	static FString RemoveTag(const FString& Tag);
};
