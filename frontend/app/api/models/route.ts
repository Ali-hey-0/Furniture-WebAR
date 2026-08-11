import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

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

export async function GET(request: Request) {
  const requested = Number(new URL(request.url).searchParams.get("limit") ?? "24");
  const limit = Number.isInteger(requested)
    ? Math.min(100, Math.max(1, requested))
    : 24;
  try {
    const upstream = new URL("/api/v1/products", backendOrigin());
    upstream.searchParams.set("limit", String(limit));
    const response = await fetch(upstream, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: AbortSignal.timeout(20_000)
    });
    const body = await response.text();
    return new NextResponse(body || null, {
      status: response.status,
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "private, no-store"
      }
    });
  } catch (error) {
    console.error("Stored product catalog proxy failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json(
      { detail: "کتابخانه مدل‌های ذخیره‌شده در دسترس نیست." },
      { status: 502 }
    );
  }
}
