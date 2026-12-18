import { useEffect } from "react";
import { useModel } from "@sarchauhan/chat";

export type CatalogModel = {
  id: string;
  label: string;
  thinkingLevels?: string[];
};
// core_server's GET /api/models.
export type Catalog = {
  defaultProviderId: string;
  providers: {
    id: string;
    label: string;
    logo?: string;
    defaultModel: string;
    models: CatalogModel[];
  }[];
};

const preloadedLogos = new Set<string>();

export function preloadCatalogLogos(catalog: Catalog | null) {
  if (!catalog || typeof window === "undefined") return;
  for (const provider of catalog.providers) {
    const url = provider.logo;
    if (!url || preloadedLogos.has(url)) continue;
    preloadedLogos.add(url);
    const img = new Image();
    img.decoding = "async";
    img.src = url;
  }
}
// The catalog provider whose model rows include `model` (the row's
// provider is the API route, not the id's prefix).
export const providerOf = (catalog: Catalog | null, model: string) =>
  catalog?.providers.find((p) => p.models.some((m) => m.id === model));
// Show the session's own model in the SDK picker once the registry loads.
export function ModelSync({
  model,
  catalog,
}: {
  model: string;
  catalog: Catalog | null;
}) {
  const { registry, setProvider } = useModel();
  useEffect(() => {
    const provider = providerOf(catalog, model);
    if (provider) setProvider(provider.id, model);
  }, [model, catalog, registry]);
  return null;
}
// The model new sessions start with: the default provider's default model.
export const defaultOf = (catalog: Catalog | null) =>
  catalog?.providers.find((p) => p.id === catalog.defaultProviderId)
    ?.defaultModel;
// The header's model: its provider and catalog label; an unlisted model shows its id.
export function modelParts(catalog: Catalog | null, model: string) {
  const provider = providerOf(catalog, model);
  const row = provider?.models.find((m) => m.id === model);
  return { provider: provider?.id ?? "", name: row ? row.label : model };
}
export const knows = (catalog: Catalog | null, model?: string) =>
  !!model &&
  !!catalog?.providers.some((p) => p.models.some((m) => m.id === model));
