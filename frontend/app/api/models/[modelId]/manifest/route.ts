import { NextResponse } from "next/server";
import {
  OFFLINE_FALLBACK_MANIFEST,
  OFFLINE_FALLBACK_MODEL_ID
} from "@/lib/fallbackManifest";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MODEL_ID_PATTERN = /^[A-Za-z0-9_-]{8,128}$/;
const DEFAULT_BACKEND_ORIGIN = "http://127.0.0.1:8000";

function backendOrigin(): string {
  const pipelineUrl = process.env.PIPELINE_API_URL?.trim();
  if (pipelineUrl) {
    return new URL(pipelineUrl).origin;
  }
  const configured =
    process.env.API_URL?.trim() ??
    process.env.NEXT_PUBLIC_API_URL?.trim() ??
    DEFAULT_BACKEND_ORIGIN;
  const parsed = new URL(configured);
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new Error("Backend API origin must use HTTP or HTTPS.");
  }
  return parsed.origin;
}

interface ManifestRouteContext {
  params: Promise<{ modelId: string }>;
}

export async function GET(
  _request: Request,
  context: ManifestRouteContext
) {
  const { modelId } = await context.params;
  if (!MODEL_ID_PATTERN.test(modelId)) {
    return NextResponse.json(
      { detail: "شناسه مدل معتبر نیست." },
      { status: 400 }
    );
  }

  if (modelId === OFFLINE_FALLBACK_MODEL_ID) {
    return NextResponse.json(OFFLINE_FALLBACK_MANIFEST, {
      headers: {
        "Cache-Control": "public, max-age=300, stale-while-revalidate=86400"
      }
    });
  }

  try {
    const upstreamUrl = new URL(
      `/api/v1/pipeline/manifests/${encodeURIComponent(modelId)}`,
      backendOrigin()
    );
    const response = await fetch(upstreamUrl, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      redirect: "follow",
      signal: AbortSignal.timeout(15_000)
    });
    const body = await response.text();
    if (!response.ok) {
      return new NextResponse(body || null, {
        status: response.status,
        headers: { "Content-Type": "application/json; charset=utf-8" }
      });
    }
    return new NextResponse(body, {
      status: 200,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "private, no-store"
      }
    });
  } catch (error) {
    console.error("Manifest proxy failed", {
      modelId,
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json(
      { detail: "مانیفست مدل در دسترس نیست." },
      { status: 502 }
    );
  }
}
