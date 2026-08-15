import {
  OFFLINE_FALLBACK_MANIFEST,
  OFFLINE_FALLBACK_MODEL_ID
} from "@/lib/fallbackManifest";
import { parseManifest } from "@/lib/manifestParser";
import {
  decodeManifestPayload,
  resolveManifestForMobile
} from "@/lib/shareManifest";
import type { ConfiguratorManifest } from "@/lib/types";

export interface MobileManifestInput {
  modelId: string;
  baseUrl: string;
  encodedManifest?: string;
  initialManifest?: ConfiguratorManifest;
  assetBaseUrl?: string;
  signal: AbortSignal;
}

export function mobileManifestEndpoint(modelId: string): string {
  // The same-origin proxy prevents S3 redirects from turning into opaque CORS
  // failures on mobile browsers.
  return `/api/models/${encodeURIComponent(modelId)}/manifest`;
}

async function fetchPublishedManifest(
  modelId: string,
  signal: AbortSignal
): Promise<ConfiguratorManifest> {
  if (modelId === OFFLINE_FALLBACK_MODEL_ID) {
    return OFFLINE_FALLBACK_MANIFEST;
  }

  const response = await fetch(mobileManifestEndpoint(modelId), {
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal
  });
  if (!response.ok) {
    throw new Error(
      response.status === 404
        ? "مدل سه‌بعدی این محصول پیدا نشد یا هنوز منتشر نشده است."
        : `دریافت اطلاعات مدل با خطای HTTP ${response.status} روبه‌رو شد.`
    );
  }
  return parseManifest((await response.json()) as unknown);
}

export async function loadMobileManifest({
  modelId,
  baseUrl,
  encodedManifest,
  initialManifest,
  assetBaseUrl,
  signal
}: MobileManifestInput): Promise<ConfiguratorManifest> {
  let manifest: ConfiguratorManifest;
  if (encodedManifest) {
    manifest = decodeManifestPayload(encodedManifest);
  } else if (initialManifest) {
    manifest = initialManifest;
  } else {
    manifest = await fetchPublishedManifest(modelId, signal);
  }

  if (manifest.model_id !== modelId) {
    throw new Error("شناسهٔ پیوند با مانیفست مدل یکسان نیست.");
  }
  return resolveManifestForMobile(manifest, baseUrl, assetBaseUrl);
}
