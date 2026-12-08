#include "UETKTagsLibrary.h"

#include "AssetRegistry/AssetRegistryModule.h"
#include "AssetRegistry/IAssetRegistry.h"
#include "GameplayTagContainer.h"
#include "GameplayTagsEditorModule.h"
#include "GameplayTagsManager.h"
#include "Modules/ModuleManager.h"
#include "UETKJson.h"

namespace
{
	// The GameplayTagsEditor module is reached through its interface only (no link dependency), so this plugin's
	// module still loads in an uncooked -game process, where editor modules aren't.
	IGameplayTagsEditorModule* TagsEditor()
	{
		return FModuleManager::GetModulePtr<IGameplayTagsEditorModule>(TEXT("GameplayTagsEditor"));
	}

	bool TagExists(const FString& Tag)
	{
		return UGameplayTagsManager::Get().RequestGameplayTag(FName(*Tag), false).IsValid();
	}
}

FString UUETKTagsLibrary::ListTags()
{
	UGameplayTagsManager& Manager = UGameplayTagsManager::Get();
	FGameplayTagContainer All;
	Manager.RequestAllGameplayTags(All, false);

	TArray<TSharedPtr<FJsonValue>> Items;
	for (const FGameplayTag& Tag : All)
	{
		FString Comment;
		TArray<FName> Sources;
		bool bExplicit = false, bRestricted = false, bAllowNonRestrictedChildren = false;
		Manager.GetTagEditorData(Tag.GetTagName(), Comment, Sources, bExplicit, bRestricted, bAllowNonRestrictedChildren);

		UETKJson::FJson Item = MakeShared<FJsonObject>();
		Item->SetStringField(TEXT("tag"), Tag.ToString());
		Item->SetStringField(TEXT("comment"), Comment);
		TArray<TSharedPtr<FJsonValue>> SourceItems;
		for (const FName& Source : Sources)
		{
			SourceItems.Add(MakeShared<FJsonValueString>(Source.ToString()));
		}
		Item->SetArrayField(TEXT("sources"), SourceItems);
		Item->SetBoolField(TEXT("explicit"), bExplicit);
		Item->SetBoolField(TEXT("restricted"), bRestricted);
		Items.Add(MakeShared<FJsonValueObject>(Item));
	}
	UETKJson::FJson Out = MakeShared<FJsonObject>();
	Out->SetArrayField(TEXT("tags"), Items);
	return UETKJson::Ok(Out);
}

FString UUETKTagsLibrary::TagReferencers(const FString& Tag)
{
	IAssetRegistry& Registry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry")).Get();
	Registry.WaitForCompletion();

	// Tag properties are registered as searchable names, so the registry knows which packages use a tag.
	TArray<FAssetIdentifier> Referencers;
	Registry.GetReferencers(FAssetIdentifier(FGameplayTag::StaticStruct(), FName(*Tag)), Referencers,
		UE::AssetRegistry::EDependencyCategory::SearchableName);

	TArray<FString> Packages;
	for (const FAssetIdentifier& Referencer : Referencers)
	{
		Packages.AddUnique(Referencer.PackageName.ToString());
	}
	Packages.Sort();
	TArray<TSharedPtr<FJsonValue>> Items;
	for (const FString& Package : Packages)
	{
		Items.Add(MakeShared<FJsonValueString>(Package));
	}
	UETKJson::FJson Out = MakeShared<FJsonObject>();
	Out->SetStringField(TEXT("tag"), Tag);
	Out->SetBoolField(TEXT("exists"), TagExists(Tag));
	Out->SetArrayField(TEXT("packages"), Items);
	return UETKJson::Ok(Out);
}

FString UUETKTagsLibrary::AddTag(const FString& Tag, const FString& Comment, const FString& Source)
{
	IGameplayTagsEditorModule* Editor = TagsEditor();
	if (!Editor)
	{
		return UETKJson::Fail(TEXT("the GameplayTagsEditor module isn't loaded (is its plugin enabled?)"));
	}
	FName SourceName = NAME_None;
	if (!Source.IsEmpty())
	{
		const FString File = Source.EndsWith(TEXT(".ini")) ? Source : Source + TEXT(".ini");
		SourceName = FName(*File);
		if (!UGameplayTagsManager::Get().FindTagSource(SourceName))
		{
			Editor->AddNewGameplayTagSource(File);
		}
	}
	if (!Editor->AddNewGameplayTagToINI(Tag, Comment, SourceName))
	{
		return UETKJson::Fail(FString::Printf(TEXT("the editor refused to add %s (see `ue.py log --grep GameplayTags`)"), *Tag));
	}
	return UETKJson::Ok();
}

FString UUETKTagsLibrary::RenameTag(const FString& OldTag, const FString& NewTag)
{
	IGameplayTagsEditorModule* Editor = TagsEditor();
	if (!Editor)
	{
		return UETKJson::Fail(TEXT("the GameplayTagsEditor module isn't loaded (is its plugin enabled?)"));
	}
	if (!Editor->RenameTagInINI(OldTag, NewTag))
	{
		return UETKJson::Fail(FString::Printf(TEXT("the editor refused to rename %s (see `ue.py log --grep GameplayTags`)"), *OldTag));
	}
	return UETKJson::Ok();
}

FString UUETKTagsLibrary::RemoveTag(const FString& Tag)
{
	IGameplayTagsEditorModule* Editor = TagsEditor();
	if (!Editor)
	{
		return UETKJson::Fail(TEXT("the GameplayTagsEditor module isn't loaded (is its plugin enabled?)"));
	}
	const TSharedPtr<FGameplayTagNode> Node = UGameplayTagsManager::Get().FindTagNode(FName(*Tag));
	if (!Node.IsValid())
	{
		return UETKJson::Fail(FString::Printf(TEXT("no tag %s"), *Tag));
	}
	if (!Editor->DeleteTagFromINI(Node))
	{
		return UETKJson::Fail(FString::Printf(TEXT("the editor refused to remove %s (see `ue.py log --grep GameplayTags`)"), *Tag));
	}
	return UETKJson::Ok();
}
