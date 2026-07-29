import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_GLB_BYTES = 100 * 1024 * 1024;
const DEFAULT_AR_EXPORT_URL =
  "http://127.0.0.1:8000/api/v1/ar/export-usdz";

function arExportUrl(): string {
  const configured = process.env.AR_EXPORT_API_URL ?? DEFAULT_AR_EXPORT_URL;
  const parsed = new URL(configured);
  if (!["http:", "https:"].includes(parsed.protocol)) {
    throw new Error("AR_EXPORT_API_URL must use HTTP or HTTPS");
  }
  return parsed.toString();
}

export async function POST(request: Request) {
  try {
    const incoming = await request.formData();
    const mesh = incoming.get("mesh");
    if (!(mesh instanceof File)) {
      return NextResponse.json(
        { detail: "A multipart GLB field named 'mesh' is required." },
        { status: 422 }
      );
    }
    if (mesh.size < 12 || mesh.size > MAX_GLB_BYTES) {
      return NextResponse.json(
        { detail: "GLB must be between 12 bytes and 100 MB." },
        { status: 413 }
      );
    }
    const magic = new Uint8Array(await mesh.slice(0, 4).arrayBuffer());
    if (String.fromCharCode(...magic) !== "glTF") {
      return NextResponse.json(
        { detail: "The uploaded mesh is not a binary GLB." },
        { status: 400 }
      );
    }

    const formData = new FormData();
    formData.append("mesh", mesh, mesh.name || "configurator.glb");
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 65_000);
    let upstream: Response;
    try {
      upstream = await fetch(arExportUrl(), {
        method: "POST",
        body: formData,
        headers: { Accept: "model/vnd.usdz+zip" },
        cache: "no-store",
        signal: controller.signal
      });
    } finally {
      clearTimeout(timeout);
    }

    const body = await upstream.arrayBuffer();
    return new Response(body, {
      status: upstream.status,
      headers: {
        "Content-Type":
          upstream.headers.get("content-type") ?? "model/vnd.usdz+zip",
        "Content-Disposition":
          upstream.headers.get("content-disposition") ??
          'inline; filename="furniture.usdz"',
        "Cache-Control": "private, max-age=300",
        ...(upstream.headers.get("x-ar-fallback")
          ? { "X-AR-Fallback": upstream.headers.get("x-ar-fallback")! }
          : {})
      }
    });
  } catch (error) {
    const detail =
      error instanceof Error && error.name === "AbortError"
        ? "USDZ export timed out."
        : "USDZ export is currently unavailable.";
    console.error("USDZ proxy failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json({ detail }, { status: 502 });
  }
}
