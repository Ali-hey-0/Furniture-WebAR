import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const SAFE_SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
const MAX_KEY_LENGTH = 1024;

interface AssetRouteContext {
  params: Promise<{ path: string[] }>;
}
function configuredAssetBase(): URL {
  const raw =
    process.env.NEXT_PUBLIC_ASSET_URL?.trim() ||
    process.env.PUBLIC_CDN_URL?.trim();
  if (!raw) {
    throw new Error("Public asset origin is not configured.");
  }
  const base = new URL(raw);
  if (base.protocol !== "https:" && base.protocol !== "http:") {
    throw new Error("Public asset origin must use HTTP or HTTPS.");
  }
  base.search = "";
  base.hash = "";
  return base;
}

function safeAssetKey(pathSegments: string[]): string {
  if (!Array.isArray(pathSegments) || pathSegments.length === 0) {
    throw new Error("Asset path is empty.");
  }
  if (pathSegments.some((segment) => !SAFE_SEGMENT.test(segment))) {
    throw new Error("Asset path contains an unsafe segment.");
  }
  const key = pathSegments.join("/");
  if (key.length > MAX_KEY_LENGTH) {
    throw new Error("Asset path is too long.");
  }
  return key;
}

function upstreamAssetUrl(key: string): URL {
  const base = configuredAssetBase();
  const basePath = base.pathname.replace(/\/+$/, "");
  const path = `${basePath}/${key}`.replace(/\/+/g, "/");
  return new URL(path, base.origin);
}

function internalAssetUrl(key: string): URL | null {
  const configured = process.env.ASSET_PROXY_UPSTREAM?.trim();
  const pipeline = process.env.PIPELINE_API_URL?.trim();
  const raw = configured || pipeline;
  if (!raw) {
    return null;
  }
  try {
    const base = new URL(raw);
    if (base.protocol !== "http:" && base.protocol !== "https:") {
      return null;
    }
    // PIPELINE_API_URL normally ends in /api/v1/pipeline/process.  Use only
    // its origin so a deployment can also provide an explicit upstream path.
    const configuredPath = configured
      ? base.pathname.replace(/\/+$/, "")
      : "/api/v1/assets";
    const path = `${configuredPath}/${key}`.replace(/\/+/g, "/");
    return new URL(path, base.origin);
  } catch {
    return null;
  }
}

function responseHeaders(upstream: Response): Headers {
  const headers = new Headers();
  for (const name of [
    "accept-ranges",
    "cache-control",
    "content-disposition",
    "content-length",
    "content-range",
    "content-type",
    "etag",
    "last-modified"
  ]) {
    const value = upstream.headers.get(name);
    if (value) {
      headers.set(name, value);
    }
  }
  headers.set("Access-Control-Allow-Origin", "*");
  headers.set("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS");
  headers.set(
    "Access-Control-Allow-Headers",
    "Range, If-None-Match, If-Modified-Since"
  );
  headers.set(
    "Access-Control-Expose-Headers",
    "Accept-Ranges, Content-Length, Content-Range, ETag"
  );
  headers.set("Cross-Origin-Resource-Policy", "cross-origin");
  headers.set("Content-Disposition", "inline");
  return headers;
}

export async function OPTIONS(): Promise<Response> {
  return new Response(null, {
    status: 204,
    headers: {
      "Access-Control-Allow-Origin": "*",
      "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
      "Access-Control-Allow-Headers":
        "Range, If-None-Match, If-Modified-Since",
      "Access-Control-Max-Age": "600"
    }
  });
}

export async function GET(
  request: Request,
  context: AssetRouteContext
): Promise<Response> {
  return proxyAsset(request, context, "GET");
}

export async function HEAD(
  request: Request,
  context: AssetRouteContext
): Promise<Response> {
  return proxyAsset(request, context, "HEAD");
}

async function proxyAsset(
  request: Request,
  context: AssetRouteContext,
  method: "GET" | "HEAD"
): Promise<Response> {
  let key: string;
  let target: URL;
  try {
    const params = await context.params;
    key = safeAssetKey(params.path);
    target = upstreamAssetUrl(key);
  } catch (error) {
    return NextResponse.json(
      {
        detail:
          error instanceof Error ? error.message : "Invalid asset path."
      },
      { status: 400 }
    );
  }

  const requestHeaders = new Headers();
  for (const name of ["range", "if-none-match", "if-modified-since"]) {
    const value = request.headers.get(name);
    if (value) {
      requestHeaders.set(name, value);
    }
  }

  const candidates = [internalAssetUrl(key), target].filter(
    (candidate): candidate is URL => candidate !== null
  );
  let lastError: unknown = null;
  for (const candidate of candidates) {
    try {
      const upstream = await fetch(candidate, {
        method,
        headers: requestHeaders,
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(30_000)
      });
      if (upstream.ok || upstream.status === 304 || upstream.status === 206) {
        return new NextResponse(method === "HEAD" ? null : upstream.body, {
          status: upstream.status,
          headers: responseHeaders(upstream)
        });
      }
      // Preserve upstream 4xx/5xx responses rather than hiding a real object
      // store error behind a generic proxy failure.
      return new NextResponse(method === "HEAD" ? null : upstream.body, {
        status: upstream.status,
        headers: responseHeaders(upstream)
      });
    } catch (error) {
      lastError = error;
      console.warn("Asset proxy candidate failed", {
        key,
        target: candidate.toString(),
        error: error instanceof Error ? error.message : String(error)
      });
    }
  }
  console.error("Asset proxy failed", {
    key,
    error: lastError instanceof Error ? lastError.message : String(lastError)
  });
  return NextResponse.json(
    { detail: "The requested asset is temporarily unavailable." },
    { status: 502 }
  );
}
