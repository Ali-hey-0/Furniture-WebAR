import { parseManifest } from "@/lib/manifestParser";
import type { ConfiguratorManifest } from "@/lib/types";

const MAX_ENCODED_MANIFEST_LENGTH = 8192;

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary);
}

function base64ToBytes(encoded: string): Uint8Array {
  const binary = atob(encoded);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

export function encodeManifestPayload(
  manifest: ConfiguratorManifest
): string {
  const encoded = bytesToBase64(
    new TextEncoder().encode(JSON.stringify(manifest))
  )
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
  if (encoded.length > MAX_ENCODED_MANIFEST_LENGTH) {
    throw new Error("The manifest is too large for a mobile share URL.");
  }
  return encoded;
}

export function decodeManifestPayload(
  encoded: string
): ConfiguratorManifest {
  if (!encoded || encoded.length > MAX_ENCODED_MANIFEST_LENGTH) {
    throw new Error("The shared manifest payload is invalid.");
  }
  const normalized = encoded.replace(/-/g, "+").replace(/_/g, "/");
  const padding = "=".repeat((4 - (normalized.length % 4)) % 4);
  const json = new TextDecoder().decode(
    base64ToBytes(normalized + padding)
  );
  return parseManifest(JSON.parse(json) as unknown);
}

export function buildMobileViewerUrl(
  manifest: ConfiguratorManifest,
  baseUrl: string
): string {
  const url = new URL(baseUrl);
  url.pathname = `/ar/${encodeURIComponent(manifest.model_id)}`;
  url.hash = "";
  url.search = "";
  return url.toString();
}

export function readSharedManifest(
  locationUrl: string,
  expectedModelId?: string
): ConfiguratorManifest | null {
  const encoded = new URL(locationUrl).searchParams.get("manifest");
  if (!encoded) {
    return null;
  }
  const manifest = decodeManifestPayload(encoded);
  if (expectedModelId && manifest.model_id !== expectedModelId) {
    throw new Error("The shared manifest does not match the requested model.");
  }
  return manifest;
}

function isLoopbackHostname(hostname: string): boolean {
  const normalized = hostname.toLowerCase().replace(/^\[|\]$/g, "");
  return (
    normalized === "localhost" ||
    normalized === "127.0.0.1" ||
    normalized === "::1"
  );
}

function backendBaseForViewer(
  viewerUrl: URL,
  assetBaseUrl?: string
): URL {
  if (assetBaseUrl?.trim()) {
    return new URL(assetBaseUrl);
  }
  const backendUrl = new URL(viewerUrl.origin);
  backendUrl.port = "8000";
  return backendUrl;
}

function resolveSharedAssetUrl(
  rawUrl: string,
  viewerUrl: URL,
  assetBaseUrl?: string
): string {
  if (rawUrl.startsWith("/")) {
    if (!rawUrl.startsWith("/static/")) {
      return rawUrl;
    }
    return new URL(
      rawUrl,
      backendBaseForViewer(viewerUrl, assetBaseUrl)
    ).toString();
  }

  const sourceUrl = new URL(rawUrl);
  if (
    sourceUrl.protocol === "https:" ||
    !isLoopbackHostname(sourceUrl.hostname)
  ) {
    return sourceUrl.toString();
  }

  const targetBase = backendBaseForViewer(viewerUrl, assetBaseUrl);
  const rewritten = new URL(
    `${sourceUrl.pathname}${sourceUrl.search}`,
    targetBase
  );
  rewritten.hash = "";
  return rewritten.toString();
}

/**
 * Make desktop-generated manifests reachable from a phone on the same LAN.
 * Browser-local fallback assets remain root-relative to the Next.js origin,
 * while backend loopback/static URLs are rebased to the public asset host.
 */
export function resolveManifestForMobile(
  manifest: ConfiguratorManifest,
  viewerBaseUrl: string,
  assetBaseUrl?: string
): ConfiguratorManifest {
  const viewerUrl = new URL(viewerBaseUrl);
  const rewrite = (url: string) =>
    resolveSharedAssetUrl(url, viewerUrl, assetBaseUrl);
  const zones = Object.fromEntries(
    Object.entries(manifest.zones).map(([zoneName, maps]) => [
      zoneName,
      {
        albedo_url: rewrite(maps.albedo_url),
        normal_url: rewrite(maps.normal_url),
        orm_url: rewrite(maps.orm_url)
      }
    ])
  );

  return parseManifest({
    ...manifest,
    geometry_url: rewrite(manifest.geometry_url),
    ...(manifest.usdz_url ? { usdz_url: rewrite(manifest.usdz_url) } : {}),
    ...(manifest.geometry_provenance
      ? {
          geometry_provenance: {
            ...manifest.geometry_provenance,
            // Provider diagnostics belong in server logs, not a public QR URL.
            provider_errors: []
          }
        }
      : {}),
    zones
  });
}
