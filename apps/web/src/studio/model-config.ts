export type ModelMode = "test" | "api";
export type ModelOption = { name: string; dimensions?: number | null };
export type ModelCatalog = {
  online: boolean;
  models: ModelOption[];
  embeddingModels?: ModelOption[];
  message: string;
};
export type ModelProfile = ModelCatalog & {
  mode: ModelMode;
  label: string;
  model: string;
  baseUrl: string;
  apiKeySet: boolean;
  enabled: boolean;
  configured: boolean;
};
export type ModelConfig = {
  mode: ModelMode;
  profiles: ModelProfile[];
  embeddingModel: string;
  embedding: ModelCatalog & { model: string; baseUrl: string; dimensions: number };
};
