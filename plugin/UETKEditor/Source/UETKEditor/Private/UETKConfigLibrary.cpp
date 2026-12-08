#include "UETKConfigLibrary.h"

#include "HAL/IConsoleManager.h"
#include "Misc/ConfigCacheIni.h"
#include "UETKJson.h"
#include "UObject/Class.h"
#include "UObject/UObjectGlobals.h"

FString UUETKConfigLibrary::GetConfigValues(const FString& Type, const FString& Section, const FString& Key)
{
	if (!GConfig)
	{
		return UETKJson::Fail(TEXT("GConfig is not set up"));
	}
	// A known branch name ("Engine") gives the combined file's name; anything else comes back unchanged.
	const FString Filename = GConfig->GetConfigFilename(*Type);
	TArray<FString> Values;
	GConfig->GetArray(*Section, *Key, Values, Filename);

	UETKJson::FJson Out = MakeShared<FJsonObject>();
	Out->SetStringField(TEXT("type"), Type);
	Out->SetStringField(TEXT("file"), Filename);
	Out->SetBoolField(TEXT("found"), GConfig->FindConfigFile(Filename) != nullptr);
	TArray<TSharedPtr<FJsonValue>> Items;
	for (const FString& Value : Values)
	{
		Items.Add(MakeShared<FJsonValueString>(Value));
	}
	Out->SetArrayField(TEXT("values"), Items);
	return UETKJson::Ok(Out);
}

FString UUETKConfigLibrary::DescribeConsoleVariable(const FString& Name)
{
	UETKJson::FJson Out = MakeShared<FJsonObject>();
	IConsoleVariable* CVar = IConsoleManager::Get().FindConsoleVariable(*Name, false);
	Out->SetBoolField(TEXT("exists"), CVar != nullptr);
	if (CVar)
	{
		const EConsoleVariableFlags Flags = CVar->GetFlags();
		Out->SetStringField(TEXT("value"), CVar->GetString());
		Out->SetStringField(TEXT("set_by"), GetConsoleVariableSetByName((EConsoleVariableFlags)(Flags & ECVF_SetByMask)));
		Out->SetBoolField(TEXT("read_only"), (Flags & ECVF_ReadOnly) != 0);
	}
	return UETKJson::Ok(Out);
}

FString UUETKConfigLibrary::DescribeConfigClass(const FString& Section)
{
	UETKJson::FJson Out = MakeShared<FJsonObject>();
	const UClass* Class = FindObject<UClass>(nullptr, *Section);
	Out->SetBoolField(TEXT("exists"), Class != nullptr);
	if (Class)
	{
		Out->SetStringField(TEXT("class_config"), Class->ClassConfigName.ToString());
		Out->SetBoolField(TEXT("default_config"), Class->HasAnyClassFlags(CLASS_DefaultConfig));
		Out->SetBoolField(TEXT("per_object"), Class->HasAnyClassFlags(CLASS_PerObjectConfig));
	}
	return UETKJson::Ok(Out);
}
