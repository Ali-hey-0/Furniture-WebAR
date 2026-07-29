import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const DEFAULT_BAKE_URL =
  "http://127.0.0.1:8000/api/v1/ar/bake-configured-asset";

function bakeUrl(): string {
  const configured = process.env.AR_BAKE_API_URL ?? DEFAULT_BAKE_URL;
  const parsed = new URL(configured);
  if (!["http:", "https:"].includes(parsed.protocol)) {
    throw new Error("AR_BAKE_API_URL must use HTTP or HTTPS");
  }
  return parsed.toString();
}

export async function POST(request: Request) {
  try {
    const body = await request.text();
    if (!body || body.length > 256 * 1024) {
      return NextResponse.json(
        { detail: "Invalid bake request body." },
        { status: 422 }
      );
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 60_000);
    let upstream: Response;
    try {
      upstream = await fetch(bakeUrl(), {
        method: "POST",
        body,
        headers: {
          "Content-Type": request.headers.get("content-type") ?? "application/json",
          Accept: "application/json"
        },
        cache: "no-store",
        signal: controller.signal
      });
    } finally {
      clearTimeout(timeout);
    }
    const responseBody = await upstream.text();
    return new Response(responseBody, {
      status: upstream.status,
      headers: {
        "Content-Type":
          upstream.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store"
      }
    });
  } catch (error) {
    console.error("AR bake proxy failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json(
      { detail: "The material bake service is currently unavailable." },
      { status: 502 }
    );
  }
}
