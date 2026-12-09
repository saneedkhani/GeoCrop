import { useQuery } from "@tanstack/react-query";
import { api, type CatalogLayer, type FieldRow, type LayerStats, type ModelInfo } from "./client";

export const useLayers = () =>
  useQuery({ queryKey: ["layers"], queryFn: () => api<CatalogLayer[]>("/layers") });

export const useModels = () =>
  useQuery({ queryKey: ["models"], queryFn: () => api<{ models: ModelInfo[]; registry_errors: string[] }>("/models") });

export const useStats = (layerId: string | undefined) =>
  useQuery({ queryKey: ["stats", layerId], queryFn: () => api<LayerStats>(`/stats?layer=${layerId}`), enabled: !!layerId });

export const useFields = (aoi: string | undefined, q: string) =>
  useQuery({
    queryKey: ["fields", aoi, q],
    queryFn: () => api<FieldRow[]>(`/fields?limit=200${aoi ? `&aoi=${aoi}` : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}`),
  });

/** Total number of field regions for the same filters as useFields (that list is capped at 200). */
export const useFieldCount = (aoi: string | undefined, q: string) =>
  useQuery({
    queryKey: ["fields", "count", aoi, q],
    queryFn: () => api<{ count: number }>(`/fields/count${aoi ? `?aoi=${aoi}` : "?"}${q ? `${aoi ? "&" : ""}q=${encodeURIComponent(q)}` : ""}`),
    enabled: !!aoi,
  });

/** The current crop-type layer among `layers`: the newest one made by the active model, else the newest of all. */
export function currentCropType(layers: CatalogLayer[]): CatalogLayer | undefined {
  const crop = layers.filter((l) => l.kind === "croptype");
  return crop.filter((l) => !l.superseded).at(-1) ?? crop.at(-1);
}

/** The reference crop-type layer: the current result of the first mapped area (AOI 1). */
export function pickCropTypeLayer(layers: CatalogLayer[]): CatalogLayer | undefined {
  const first = layers.find((l) => l.kind === "croptype");
  return first && currentCropType(layers.filter((l) => l.aoi_id === first.aoi_id));
}
