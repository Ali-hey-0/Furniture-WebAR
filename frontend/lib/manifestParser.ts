import type {
  ConfiguratorManifest,
  DimensionVarianceRatios,
  GeometryProvenance,
  MaterialMaps,
  ModelDimensions,
  ScaleQAMetadata,
  ZoneConfig
} from "@/lib/types";

const MAX_PAYLOAD_MB = 5;
const ZONE_NAME_PATTERN = /^zone_[a-z0-9][a-z0-9_-]*$/;
const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);

type JsonRecord = Record<string, unknown>;
const ROOT_FIELDS = new Set([
  "model_id",
  "geometry_url",
  "usdz_url",
  "dimensions",
  "geometry_provenance",
  "material_mode",
  "zones",
  "payload_size_mb",
  "qa_passed",
  "qa_status",
  "scale_qa"
]);
const MATERIAL_FIELDS = new Set(["albedo_url", "normal_url", "orm_url"]);
const DIMENSION_FIELDS = new Set(["width_m", "height_m", "depth_m"]);
const PROVENANCE_FIELDS = new Set([
  "provider",
  "fallback_used",
  "source_count",
  "provider_errors",
  "metric_scale_source",
  "uniform_scale_factor"
]);
const SCALE_QA_FIELDS = new Set([
  "tolerance_ratio",
  "within_tolerance",
  "expected_dimensions",
  "measured_dimensions",
  "variance_ratios",
  "ground_axis",
  "ground_offset_m",
  "axis_scale_factors"
]);
const VARIANCE_FIELDS = new Set([
  "width_ratio",
  "height_ratio",
  "depth_ratio"
]);

export class ManifestValidationError extends Error {
  readonly path: string;

  constructor(path: string, message: string) {
    super(`${path}: ${message}`);
    this.name = "ManifestValidationError";
    this.path = path;
  }
}

function assertRecord(value: unknown, path: string): JsonRecord {
  if (value === null || typeof value !== "object" || Array.isArray(value)) {
    throw new ManifestValidationError(path, "expected an object");
  }

  return value as JsonRecord;
}

function assertAllowedKeys(
  record: JsonRecord,
  allowedKeys: Set<string>,
  path: string
): void {
  const unknownKeys = Object.keys(record).filter(
    (key) => !allowedKeys.has(key)
  );
  if (unknownKeys.length > 0) {
    throw new ManifestValidationError(
      path,
      `contains unsupported field "${unknownKeys[0]}"`
    );
  }
}

function readString(
  record: JsonRecord,
  key: string,
  path: string,
  maximumLength = 2048
): string {
  const value = record[key];
  if (typeof value !== "string" || value.trim().length === 0) {
    throw new ManifestValidationError(`${path}.${key}`, "expected a non-empty string");
  }

  const normalized = value.trim();
  if (normalized.length > maximumLength) {
    throw new ManifestValidationError(
      `${path}.${key}`,
      `must not exceed ${maximumLength} characters`
    );
  }
  return normalized;
}

export function sanitizeAssetUrl(rawUrl: string, path = "url"): string {
  if (rawUrl.startsWith("/")) {
    if (rawUrl.startsWith("//")) {
      throw new ManifestValidationError(path, "protocol-relative URLs are not allowed");
    }
    return rawUrl;
  }

  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new ManifestValidationError(path, "must be an absolute HTTP(S) URL or root-relative path");
  }

  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    throw new ManifestValidationError(path, "only HTTP(S) asset URLs are allowed");
  }
  if (parsed.username || parsed.password) {
    throw new ManifestValidationError(path, "embedded URL credentials are not allowed");
  }

  parsed.hash = "";
  return parsed.toString();
}

function parseMaterialMaps(value: unknown, path: string): MaterialMaps {
  const record = assertRecord(value, path);
  assertAllowedKeys(record, MATERIAL_FIELDS, path);

  return {
    albedo_url: sanitizeAssetUrl(
      readString(record, "albedo_url", path),
      `${path}.albedo_url`
    ),
    normal_url: sanitizeAssetUrl(
      readString(record, "normal_url", path),
      `${path}.normal_url`
    ),
    orm_url: sanitizeAssetUrl(
      readString(record, "orm_url", path),
      `${path}.orm_url`
    )
  };
}

function parseDimensionsAt(value: unknown, path: string): ModelDimensions {
  const record = assertRecord(value, path);
  assertAllowedKeys(record, DIMENSION_FIELDS, path);

  const readDimension = (key: keyof ModelDimensions): number => {
    const dimension = record[key];
    if (
      typeof dimension !== "number" ||
      !Number.isFinite(dimension) ||
      dimension <= 0 ||
      dimension > 100
    ) {
      throw new ManifestValidationError(
        `${path}.${key}`,
        "must be a finite value greater than 0 and at most 100 metres"
      );
    }
    return dimension;
  };

  return Object.freeze({
    width_m: readDimension("width_m"),
    height_m: readDimension("height_m"),
    depth_m: readDimension("depth_m")
  });
}

function parseDimensions(value: unknown): ModelDimensions {
  return parseDimensionsAt(value, "manifest.dimensions");
}

function parseScaleQA(value: unknown): ScaleQAMetadata | undefined {
  if (value === undefined || value === null) {
    return undefined;
  }
  const path = "manifest.scale_qa";
  const record = assertRecord(value, path);
  assertAllowedKeys(record, SCALE_QA_FIELDS, path);
  const tolerance = record.tolerance_ratio;
  const withinTolerance = record.within_tolerance;
  const groundAxis = record.ground_axis;
  const groundOffset = record.ground_offset_m;
  const scales = record.axis_scale_factors;
  if (
    typeof tolerance !== "number" ||
    !Number.isFinite(tolerance) ||
    tolerance <= 0 ||
    tolerance > 1
  ) {
    throw new ManifestValidationError(
      `${path}.tolerance_ratio`,
      "must be a finite ratio greater than 0 and at most 1"
    );
  }
  if (typeof withinTolerance !== "boolean") {
    throw new ManifestValidationError(
      `${path}.within_tolerance`,
      "expected a boolean"
    );
  }
  if (groundAxis !== "Y") {
    throw new ManifestValidationError(
      `${path}.ground_axis`,
      'must be "Y" for glTF WebAR'
    );
  }
  if (
    typeof groundOffset !== "number" ||
    !Number.isFinite(groundOffset) ||
    groundOffset < 0
  ) {
    throw new ManifestValidationError(
      `${path}.ground_offset_m`,
      "must be a finite non-negative number"
    );
  }
  if (
    !Array.isArray(scales) ||
    scales.length !== 3 ||
    scales.some(
      (scale) =>
        typeof scale !== "number" ||
        !Number.isFinite(scale) ||
        scale <= 0
    )
  ) {
    throw new ManifestValidationError(
      `${path}.axis_scale_factors`,
      "must contain three finite positive scale factors"
    );
  }
  const varianceRecord = assertRecord(
    record.variance_ratios,
    `${path}.variance_ratios`
  );
  assertAllowedKeys(
    varianceRecord,
    VARIANCE_FIELDS,
    `${path}.variance_ratios`
  );
  const readVariance = (
    key: keyof DimensionVarianceRatios
  ): number => {
    const variance = varianceRecord[key];
    if (
      typeof variance !== "number" ||
      !Number.isFinite(variance) ||
      variance < 0
    ) {
      throw new ManifestValidationError(
        `${path}.variance_ratios.${key}`,
        "must be a finite non-negative ratio"
      );
    }
    return variance;
  };
  return Object.freeze({
    tolerance_ratio: tolerance,
    within_tolerance: withinTolerance,
    expected_dimensions: parseDimensionsAt(
      record.expected_dimensions,
      `${path}.expected_dimensions`
    ),
    measured_dimensions: parseDimensionsAt(
      record.measured_dimensions,
      `${path}.measured_dimensions`
    ),
    variance_ratios: Object.freeze({
      width_ratio: readVariance("width_ratio"),
      height_ratio: readVariance("height_ratio"),
      depth_ratio: readVariance("depth_ratio")
    }),
    ground_axis: "Y",
    ground_offset_m: groundOffset,
    axis_scale_factors: Object.freeze([
      scales[0],
      scales[1],
      scales[2]
    ]) as [number, number, number]
  });
}

function parseGeometryProvenance(
  value: unknown
): GeometryProvenance | undefined {
  if (value === undefined || value === null) {
    return undefined;
  }
  const path = "manifest.geometry_provenance";
  const record = assertRecord(value, path);
  assertAllowedKeys(record, PROVENANCE_FIELDS, path);
  const provider = readString(record, "provider", path, 128);
  const fallbackUsed = record.fallback_used;
  const sourceCount = record.source_count;
  const providerErrors = record.provider_errors;
  const metricScaleSource = record.metric_scale_source;
  const uniformScaleFactor = record.uniform_scale_factor;

  if (typeof fallbackUsed !== "boolean") {
    throw new ManifestValidationError(
      `${path}.fallback_used`,
      "expected a boolean"
    );
  }
  if (
    typeof sourceCount !== "number" ||
    !Number.isInteger(sourceCount) ||
    sourceCount < 1 ||
    sourceCount > 128
  ) {
    throw new ManifestValidationError(
      `${path}.source_count`,
      "must be an integer between 1 and 128"
    );
  }
  if (!Array.isArray(providerErrors) || providerErrors.length > 32) {
    throw new ManifestValidationError(
      `${path}.provider_errors`,
      "must be an array containing at most 32 messages"
    );
  }
  const normalizedErrors = providerErrors.map((error, index) => {
    if (
      typeof error !== "string" ||
      error.trim().length === 0 ||
      error.trim().length > 512
    ) {
      throw new ManifestValidationError(
        `${path}.provider_errors.${index}`,
        "must be a non-empty string of at most 512 characters"
      );
    }
    return error.trim();
  });

  if (
    metricScaleSource !== undefined &&
    metricScaleSource !== null &&
    (typeof metricScaleSource !== "string" ||
      metricScaleSource.trim().length === 0 ||
      metricScaleSource.trim().length > 100)
  ) {
    throw new ManifestValidationError(
      `${path}.metric_scale_source`,
      "must be null or a non-empty string of at most 100 characters"
    );
  }
  if (
    uniformScaleFactor !== undefined &&
    uniformScaleFactor !== null &&
    (typeof uniformScaleFactor !== "number" ||
      !Number.isFinite(uniformScaleFactor) ||
      uniformScaleFactor <= 0 ||
      uniformScaleFactor > 1_000_000)
  ) {
    throw new ManifestValidationError(
      `${path}.uniform_scale_factor`,
      "must be null or a finite positive number"
    );
  }

  const provenance: GeometryProvenance = {
    provider,
    fallback_used: fallbackUsed,
    source_count: sourceCount,
    provider_errors: Object.freeze(normalizedErrors) as string[]
  };
  if (typeof metricScaleSource === "string") {
    provenance.metric_scale_source = metricScaleSource.trim();
  }
  if (typeof uniformScaleFactor === "number") {
    provenance.uniform_scale_factor = uniformScaleFactor;
  }
  return Object.freeze(provenance);
}

function parseZones(value: unknown): ZoneConfig {
  const record = assertRecord(value, "manifest.zones");
  const entries = Object.entries(record);
  if (entries.length === 0) {
    throw new ManifestValidationError("manifest.zones", "must contain at least one zone");
  }

  const zones: ZoneConfig = Object.create(null) as ZoneConfig;
  for (const [zoneName, maps] of entries) {
    if (FORBIDDEN_KEYS.has(zoneName) || !ZONE_NAME_PATTERN.test(zoneName)) {
      throw new ManifestValidationError(
        `manifest.zones.${zoneName}`,
        "zone names must match zone_<lowercase-name>"
      );
    }
    zones[zoneName] = parseMaterialMaps(maps, `manifest.zones.${zoneName}`);
  }

  if (!Object.hasOwn(zones, "zone_body")) {
    throw new ManifestValidationError(
      "manifest.zones.zone_body",
      "the canonical body zone is required"
    );
  }
  return zones;
}

export function parseManifest(rawJson: unknown): ConfiguratorManifest {
  const record = assertRecord(rawJson, "manifest");
  assertAllowedKeys(record, ROOT_FIELDS, "manifest");
  const modelId = readString(record, "model_id", "manifest", 128);
  const payloadSize = record.payload_size_mb;
  const qaPassed = record.qa_passed;
  const qaStatus = record.qa_status;
  const materialMode = record.material_mode ?? "external_maps";

  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(modelId)) {
    throw new ManifestValidationError(
      "manifest.model_id",
      "contains unsupported characters"
    );
  }
  if (
    typeof payloadSize !== "number" ||
    !Number.isFinite(payloadSize) ||
    payloadSize < 0 ||
    payloadSize > MAX_PAYLOAD_MB
  ) {
    throw new ManifestValidationError(
      "manifest.payload_size_mb",
      `must be a finite number between 0 and ${MAX_PAYLOAD_MB}`
    );
  }
  if (typeof qaPassed !== "boolean") {
    throw new ManifestValidationError("manifest.qa_passed", "expected a boolean");
  }
  if (
    qaStatus !== undefined &&
    qaStatus !== "passed" &&
    qaStatus !== "scale_warning"
  ) {
    throw new ManifestValidationError(
      "manifest.qa_status",
      'must be "passed" or "scale_warning"'
    );
  }
  if (materialMode !== "embedded_pbr" && materialMode !== "external_maps") {
    throw new ManifestValidationError(
      "manifest.material_mode",
      'must be "embedded_pbr" or "external_maps"'
    );
  }

  const usdzUrl =
    record.usdz_url === undefined || record.usdz_url === null
      ? undefined
      : sanitizeAssetUrl(
          readString(record, "usdz_url", "manifest"),
          "manifest.usdz_url"
        );
  const provenance = parseGeometryProvenance(record.geometry_provenance);
  const scaleQA = parseScaleQA(record.scale_qa);
  const manifest: ConfiguratorManifest = {
    model_id: modelId,
    geometry_url: sanitizeAssetUrl(
      readString(record, "geometry_url", "manifest"),
      "manifest.geometry_url"
    ),
    dimensions: parseDimensions(record.dimensions),
    material_mode: materialMode,
    zones: Object.freeze(parseZones(record.zones)),
    payload_size_mb: payloadSize,
    qa_passed: qaPassed
  };
  if (qaStatus) {
    manifest.qa_status = qaStatus;
  }
  if (usdzUrl) {
    manifest.usdz_url = usdzUrl;
  }
  if (provenance) {
    manifest.geometry_provenance = provenance;
  }
  if (scaleQA) {
    manifest.scale_qa = scaleQA;
  }
  return Object.freeze(manifest);
}
