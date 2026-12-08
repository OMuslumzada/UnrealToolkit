#include "UETKLandscapeLibrary.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Landscape.h"
#include "LandscapeInfo.h"
#include "LandscapeEdit.h"
#include "LandscapeEditLayer.h"
#include "LandscapeProxy.h"
#include "Materials/MaterialInterface.h"
#include "HAL/FileManager.h"
#include "Misc/FileHelper.h"
#include "ScopedTransaction.h"

#define LOCTEXT_NAMESPACE "UETKLandscape"

AActor* UUETKLandscapeLibrary::CreateLandscapeFromR16(const FString& HeightmapR16Path, int32 ComponentsX, int32 ComponentsY,
	int32 QuadsPerSection, int32 SectionsPerComponent, FVector Location, FVector Scale,
	UMaterialInterface* Material, const FString& Label)
{
	UWorld* World = GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
	if (!World)
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: no editor world"));
		return nullptr;
	}
	const bool bValidQuads = QuadsPerSection == 7 || QuadsPerSection == 15 || QuadsPerSection == 31
		|| QuadsPerSection == 63 || QuadsPerSection == 127 || QuadsPerSection == 255;
	if (!bValidQuads || (SectionsPerComponent != 1 && SectionsPerComponent != 2) || ComponentsX < 1 || ComponentsY < 1)
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: QuadsPerSection must be 2^n-1 (7..255), SectionsPerComponent 1 or 2, components >= 1"));
		return nullptr;
	}
	const int32 QuadsPerComponent = SectionsPerComponent * QuadsPerSection;
	const int32 SizeX = ComponentsX * QuadsPerComponent + 1;
	const int32 SizeY = ComponentsY * QuadsPerComponent + 1;

	TArray<uint8> Bytes;
	if (!FFileHelper::LoadFileToArray(Bytes, *HeightmapR16Path))
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: can't read %s"), *HeightmapR16Path);
		return nullptr;
	}
	if (Bytes.Num() != SizeX * SizeY * 2)
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: %s has %d bytes, expected %d x %d x 2 = %d"),
			*HeightmapR16Path, Bytes.Num(), SizeX, SizeY, SizeX * SizeY * 2);
		return nullptr;
	}
	TArray<uint16> Heights;
	Heights.SetNumUninitialized(SizeX * SizeY);
	for (int32 I = 0; I < Heights.Num(); ++I)
	{
		Heights[I] = static_cast<uint16>(Bytes[2 * I] | (Bytes[2 * I + 1] << 8));
	}

	FScopedTransaction Transaction(LOCTEXT("CreateLandscape", "Create Landscape (UETK)"));

	TMap<FGuid, TArray<uint16>> HeightDataPerLayers;
	HeightDataPerLayers.Add(FGuid(), MoveTemp(Heights));
	TMap<FGuid, TArray<FLandscapeImportLayerInfo>> MaterialLayerDataPerLayers;
	MaterialLayerDataPerLayers.Add(FGuid(), TArray<FLandscapeImportLayerInfo>());

	ALandscape* Landscape = World->SpawnActor<ALandscape>(Location, FRotator::ZeroRotator);
	if (!Landscape)
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: spawn failed"));
		return nullptr;
	}
	Landscape->LandscapeMaterial = Material;
	Landscape->SetActorRelativeScale3D(Scale);
	// As the Landscape mode does: a lighting LOD that won't crash Lightmass.
	Landscape->StaticLightingLOD = FMath::DivideAndRoundUp(FMath::CeilLogTwo((SizeX * SizeY) / (2048 * 2048) + 1), (uint32)2);

	Landscape->Import(FGuid::NewGuid(), 0, 0, SizeX - 1, SizeY - 1, SectionsPerComponent, QuadsPerSection,
		HeightDataPerLayers, TEXT(""), MaterialLayerDataPerLayers, ELandscapeImportAlphamapType::Additive,
		TArrayView<const FLandscapeLayer>());

	if (ULandscapeInfo* Info = Landscape->GetLandscapeInfo())
	{
		Info->UpdateLayerInfoMap(Landscape);
	}
	if (!Label.IsEmpty())
	{
		Landscape->SetActorLabel(Label);
	}
	return Landscape;
}

namespace
{
	ALandscape* AsLandscape(AActor* Actor)
	{
		ALandscape* Landscape = Cast<ALandscape>(Actor);
		if (!Landscape || !Landscape->GetLandscapeInfo())
		{
			UE_LOG(LogTemp, Error, TEXT("UETK landscape: %s is not a landscape"), Actor ? *Actor->GetName() : TEXT("null"));
			return nullptr;
		}
		return Landscape;
	}

	bool LayerGuid(ALandscape* Landscape, int32 Index, FGuid& Out)
	{
		const ULandscapeEditLayerBase* Layer = Landscape->GetEditLayerConst(Index);
		if (!Layer)
		{
			UE_LOG(LogTemp, Error, TEXT("UETK landscape: no edit layer %d"), Index);
			return false;
		}
		Out = Layer->GetGuid();
		return true;
	}

	bool InExtent(ULandscapeInfo* Info, int32 X1, int32 Y1, int32 X2, int32 Y2)
	{
		int32 MinX, MinY, MaxX, MaxY;
		if (!Info->GetLandscapeExtent(MinX, MinY, MaxX, MaxY) || X1 > X2 || Y1 > Y2
			|| X1 < MinX || Y1 < MinY || X2 > MaxX || Y2 > MaxY)
		{
			UE_LOG(LogTemp, Error, TEXT("UETK landscape: region %d,%d..%d,%d is outside the landscape"), X1, Y1, X2, Y2);
			return false;
		}
		return true;
	}
}

TArray<FString> UUETKLandscapeLibrary::GetLandscapeEditLayers(AActor* Actor)
{
	TArray<FString> Out;
	if (ALandscape* Landscape = AsLandscape(Actor))
	{
		for (const ULandscapeEditLayerBase* Layer : Landscape->GetEditLayersConst())
		{
			Out.Add(Layer ? Layer->GetName().ToString() : FString());
		}
	}
	return Out;
}

TArray<int32> UUETKLandscapeLibrary::GetLandscapeHeights(AActor* Actor, int32 X1, int32 Y1, int32 X2, int32 Y2, int32 EditLayerIndex)
{
	TArray<int32> Out;
	ALandscape* Landscape = AsLandscape(Actor);
	FGuid Guid;
	if (!Landscape || !LayerGuid(Landscape, EditLayerIndex, Guid) || !InExtent(Landscape->GetLandscapeInfo(), X1, Y1, X2, Y2))
	{
		return Out;
	}
	const int32 SizeX = X2 - X1 + 1;
	TArray<uint16> Data;
	Data.SetNumZeroed(SizeX * (Y2 - Y1 + 1));
	FLandscapeEditDataInterface Edit(Landscape->GetLandscapeInfo(), Guid, false);
	int32 AX1 = X1, AY1 = Y1, AX2 = X2, AY2 = Y2;   // GetHeightData narrows these to what exists
	Edit.GetHeightData(AX1, AY1, AX2, AY2, Data.GetData(), SizeX);
	Out.Reserve(Data.Num());
	for (const uint16 Value : Data)
	{
		Out.Add(Value);
	}
	return Out;
}

bool UUETKLandscapeLibrary::SetLandscapeHeights(AActor* Actor, int32 X1, int32 Y1, int32 X2, int32 Y2, const TArray<int32>& Heights,
	int32 EditLayerIndex)
{
	ALandscape* Landscape = AsLandscape(Actor);
	FGuid Guid;
	if (!Landscape || !LayerGuid(Landscape, EditLayerIndex, Guid) || !InExtent(Landscape->GetLandscapeInfo(), X1, Y1, X2, Y2))
	{
		return false;
	}
	const int32 SizeX = X2 - X1 + 1;
	if (Heights.Num() != SizeX * (Y2 - Y1 + 1))
	{
		UE_LOG(LogTemp, Error, TEXT("UETK landscape: %d heights for a %d x %d region"), Heights.Num(), SizeX, Y2 - Y1 + 1);
		return false;
	}
	TArray<uint16> Data;
	Data.Reserve(Heights.Num());
	for (const int32 Value : Heights)
	{
		Data.Add(static_cast<uint16>(FMath::Clamp(Value, 0, 65535)));
	}
	FScopedTransaction Transaction(LOCTEXT("SetHeights", "Landscape Editing: Set Heights (UETK)"));
	{
		FScopedSetLandscapeEditingLayer Scope(Landscape, Guid, [Landscape] { Landscape->RequestLayersContentUpdateForceAll(); });
		FLandscapeEditDataInterface Edit(Landscape->GetLandscapeInfo(), Guid);
		Edit.SetHeightData(X1, Y1, X2, Y2, Data.GetData(), SizeX, true);
		Edit.Flush();
	}
	return true;
}

bool UUETKLandscapeLibrary::ExportLandscapeHeightmap(AActor* Actor, const FString& Path)
{
	ALandscape* Landscape = AsLandscape(Actor);
	if (!Landscape)
	{
		return false;
	}
	Landscape->GetLandscapeInfo()->ExportHeightmap(Path);
	return IFileManager::Get().FileExists(*Path);
}

#undef LOCTEXT_NAMESPACE
