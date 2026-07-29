import fallbackManifestJson from "@/public/mocks/fallback_manifest.json";
import { parseManifest } from "@/lib/manifestParser";

export const OFFLINE_FALLBACK_MODEL_ID = "offline-fallback-sofa";

export const OFFLINE_FALLBACK_MANIFEST = parseManifest(
  fallbackManifestJson
);
