export interface MaterialMaps {
  albedo_url: string;
  normal_url: string;
  orm_url: string;
}

export type ZoneConfig = Record<string, MaterialMaps>;

export interface ModelDimensions {
  width_m: number;
  height_m: number;
  depth_m: number;
}

export interface GeometryProvenance {
  provider: string;
  fallback_used: boolean;
  source_count: number;
  provider_errors: string[];
  metric_scale_source?: string;
  uniform_scale_factor?: number;
}

export interface DimensionVarianceRatios {
  width_ratio: number;
  height_ratio: number;
  depth_ratio: number;
}

export interface ScaleQAMetadata {
  tolerance_ratio: number;
  within_tolerance: boolean;
  expected_dimensions: ModelDimensions;
  measured_dimensions: ModelDimensions;
  variance_ratios: DimensionVarianceRatios;
  ground_axis: "Y";
  ground_offset_m: number;
  axis_scale_factors: [number, number, number];
}

export interface ConfiguratorManifest {
  model_id: string;
  geometry_url: string;
  usdz_url?: string;
  dimensions: ModelDimensions;
  geometry_provenance?: GeometryProvenance;
  material_mode?: "embedded_pbr" | "external_maps";
  zones: ZoneConfig;
  payload_size_mb: number;
  qa_passed: boolean;
  qa_status?: "passed" | "scale_warning";
  scale_qa?: ScaleQAMetadata;
}

export interface StoredProduct {
  manifest: ConfiguratorManifest;
  created_at: string;
  manifest_size_bytes: number;
}

export interface ProductCatalogResponse {
  items: StoredProduct[];
}

export type ProductViewDirection = "front" | "left" | "back" | "right";

export type PipelineSource = "backend" | "fallback";

export type UploadPhase =
  | "uploading"
  | "processing"
  | "validating"
  | "fallback"
  | "complete";

export interface UploadProgress {
  phase: UploadPhase;
  percent: number;
  message: string;
}

export interface OperatorDimensionsInput {
  length: number;
  width: number;
  height: number;
  unit: "cm";
}

export interface PipelineProcessResult {
  manifest: ConfiguratorManifest;
  source: PipelineSource;
  warning?: string;
}

export type PipelineJobStatus = "processing" | "completed" | "failed";

export interface PipelineJobAccepted {
  job_id: string;
  status: "processing";
  created_at: string;
}

export interface PipelineJobProgress {
  stage: string;
  percent: number;
  message: string;
}

export interface PipelineJobResult {
  job_id: string;
  status: PipelineJobStatus;
  created_at: string;
  updated_at: string;
  progress: PipelineJobProgress;
  manifest?: ConfiguratorManifest;
  error?: string;
}

export interface MaterialBakeOverride {
  color?: string;
  albedo_url?: string;
  normal_url?: string;
  orm_url?: string;
}

export type MaterialBakeOverrides = Record<string, MaterialBakeOverride>;

export interface BakedAssetResponse {
  model_id: string;
  geometry_url: string;
  usdz_url?: string | null;
  manifest: ConfiguratorManifest;
}

export type TextureSemantic = "albedo" | "normal" | "orm";

export interface MaterialPreset {
  id: string;
  label: string;
  swatch: string;
  maps: MaterialMaps;
}

export interface RendererMetrics {
  fps: number;
  geometries: number;
  textures: number;
  contextState: "ready" | "lost" | "restoring";
}
