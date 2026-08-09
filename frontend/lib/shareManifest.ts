import { parseManifest } from "@/lib/manifestParser";
import type { ConfiguratorManifest } from "@/lib/types";

const MAX_ENCODED_MANIFEST_LENGTH = 8192;
const ASSET_PROXY_PREFIX = "/api/assets";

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

function assetProxyEnabled(): boolean {
  return process.env.NEXT_PUBLIC_ASSET_PROXY_ENABLED === "true";
}

function rewriteToSameOriginAssetProxy(
  sourceUrl: URL,
  viewerUrl: URL,
  assetBaseUrl?: string
): string | null {
  if (!assetProxyEnabled() || !assetBaseUrl?.trim()) {
    return null;
  }
  let configuredBase: URL;
  try {
    configuredBase = new URL(assetBaseUrl);
  } catch {
    return null;
  }
  if (sourceUrl.origin !== configuredBase.origin) {
    return null;
  }

  const configuredPath = configuredBase.pathname.replace(/\/+$/, "");
  let keyPath = sourceUrl.pathname;
  if (configuredPath && configuredPath !== "/") {
    if (!sourceUrl.pathname.startsWith(`${configuredPath}/`)) {
      return null;
    }
    keyPath = sourceUrl.pathname.slice(configuredPath.length);
  }
  if (!keyPath.startsWith("/") || keyPath === "/") {
    return null;
  }
  const proxied = new URL(
    `${ASSET_PROXY_PREFIX}${keyPath}`,
    viewerUrl.origin
  );
  proxied.search = sourceUrl.search;
  return proxied.toString();
}

/**
 * Liara's path-style data endpoint can require an Origin header. Native AR
 * launchers are not guaranteed to send one, so old manifests that contain
 * `https://storage.c2.liara.site/<bucket>/...` must be rewritten to the
 * bucket virtual-host URL before they are handed to Scene Viewer or Quick
 * Look. This is deliberately limited to Liara storage hosts and only runs
 * when the configured asset base is a virtual host.
 */
function rewriteLiaraPathStyleUrl(
  sourceUrl: URL,
  assetBaseUrl?: string
): string | null {
  if (!assetBaseUrl?.trim()) {
    return null;
  }

  const sourceHost = sourceUrl.hostname.toLowerCase();
  if (
    sourceHost !== "storage.c2.liara.site" &&
    sourceHost !== "storage.iran.liara.space"
  ) {
    return null;
  }

  let target: URL;
  try {
    target = new URL(assetBaseUrl);
  } catch {
    return null;
  }
  if (target.protocol !== "https:" || target.pathname !== "/") {
    return null;
  }

  const bucketHostSuffix = ".storage.c2.liara.site";
  const alternateBucketHostSuffix = ".storage.iran.liara.space";
  const bucket = target.hostname.endsWith(bucketHostSuffix)
    ? target.hostname.slice(0, -bucketHostSuffix.length)
    : target.hostname.endsWith(alternateBucketHostSuffix)
    ? target.hostname.slice(0, -alternateBucketHostSuffix.length)
    : "";
  if (!bucket || !sourceUrl.pathname.startsWith(`/${bucket}/`)) {
    return null;
  }

  target.pathname = sourceUrl.pathname.slice(bucket.length + 1);
  target.search = sourceUrl.search;
  target.hash = sourceUrl.hash;
  return target.toString();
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
  const liaraVirtualUrl = rewriteLiaraPathStyleUrl(
    sourceUrl,
    assetBaseUrl
  );
  if (liaraVirtualUrl) {
    const proxied = rewriteToSameOriginAssetProxy(
      new URL(liaraVirtualUrl),
      viewerUrl,
      assetBaseUrl
    );
    return proxied ?? liaraVirtualUrl;
  }
  const proxied = rewriteToSameOriginAssetProxy(
    sourceUrl,
    viewerUrl,
    assetBaseUrl
  );
  if (proxied) {
    return proxied;
  }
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
