// UnrealToolkit: landscapes from scripts. Python: unreal.UETKLandscapeLibrary.
#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "UETKLandscapeLibrary.generated.h"

class AActor;
class UMaterialInterface;

UCLASS()
class UETKEDITOR_API UUETKLandscapeLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Spawns a landscape in the editor world from a raw heightmap, as the Landscape mode's "Import from File" does.
	 *
	 * HeightmapR16Path: 16-bit little-endian heights, row by row (X fastest), (ComponentsX * QuadsPerComponent + 1)
	 * by (ComponentsY * QuadsPerComponent + 1) samples, QuadsPerComponent = SectionsPerComponent * QuadsPerSection.
	 * A sample's height is (Value - 32768) / 128 * Scale.Z cm: with Scale.Z 100, one unit is 0.78 cm and 32768 is Z 0.
	 * QuadsPerSection: 7, 15, 31, 63, 127 or 255. SectionsPerComponent: 1 or 2.
	 * Location: the landscape's first sample (its min X, min Y corner); Scale: cm per quad in X and Y, Z as above.
	 * Returns the landscape, or null (the reason is logged) if the file's size doesn't match. Not for grid-based
	 * (World Partition) worlds larger than one region.
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Landscape")
	static AActor* CreateLandscapeFromR16(const FString& HeightmapR16Path, int32 ComponentsX, int32 ComponentsY,
		int32 QuadsPerSection, int32 SectionsPerComponent, FVector Location, FVector Scale,
		UMaterialInterface* Material, const FString& Label);

	/** A landscape's edit layers, by name, in order (the index is what the height functions take). Empty if it has none. */
	UFUNCTION(BlueprintCallable, Category = "UETK|Landscape")
	static TArray<FString> GetLandscapeEditLayers(AActor* Landscape);

	/**
	 * Reads the raw heights (0..65535, 32768 = Z 0, as in CreateLandscapeFromR16) of samples X1..X2, Y1..Y2 (inclusive,
	 * in the landscape's own sample coordinates: the sample at world W is (W - landscape location) / scale), row by row.
	 * EditLayerIndex: the edit layer to read (see GetLandscapeEditLayers); a layer other than the first holds
	 * offsets around 32768. Returns an empty array if the region is outside the landscape.
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Landscape")
	static TArray<int32> GetLandscapeHeights(AActor* Landscape, int32 X1, int32 Y1, int32 X2, int32 Y2, int32 EditLayerIndex);

	/**
	 * Writes raw heights into an edit layer, as a sculpting tool does (one undoable transaction), and updates the
	 * landscape. Heights: (X2 - X1 + 1) * (Y2 - Y1 + 1) values, row by row, clamped to 0..65535.
	 */
	UFUNCTION(BlueprintCallable, Category = "UETK|Landscape")
	static bool SetLandscapeHeights(AActor* Landscape, int32 X1, int32 Y1, int32 X2, int32 Y2, const TArray<int32>& Heights,
		int32 EditLayerIndex);

	/** Writes the landscape's final heights (all edit layers) to a file, as the Landscape mode's Export does
	 *  (.r16 raw, or .png 16-bit, by the extension). */
	UFUNCTION(BlueprintCallable, Category = "UETK|Landscape")
	static bool ExportLandscapeHeightmap(AActor* Landscape, const FString& Path);
};
