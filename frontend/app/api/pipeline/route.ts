import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
const MAX_VIDEO_BYTES = 60 * 1024 * 1024;
const MAX_TOTAL_UPLOAD_BYTES = 60 * 1024 * 1024;
const MAX_IMAGE_COUNT = 8;
const DEFAULT_PIPELINE_URL =
  "http://127.0.0.1:8000/api/v1/pipeline/process";

function pipelineUrl(): string {
  const configured = process.env.PIPELINE_API_URL ?? DEFAULT_PIPELINE_URL;
  const parsed = new URL(configured);
  if (!["http:", "https:"].includes(parsed.protocol)) {
    throw new Error("PIPELINE_API_URL must use HTTP or HTTPS");
  }
  return parsed.toString();
}

export async function POST(request: Request) {
  try {
    const incoming = await request.formData();
    const singleImage = incoming.get("image") ?? incoming.get("file");
    const multiImages = incoming
      .getAll("files")
      .filter((value): value is File => value instanceof File);
    const images =
      singleImage instanceof File ? [singleImage, ...multiImages] : multiImages;
    const videoValue = incoming.get("video");
    const video = videoValue instanceof File ? videoValue : null;

    if (images.length === 0 && !video) {
      return NextResponse.json(
        {
          detail:
            "At least one multipart source is required: image, files, or video."
        },
        { status: 422 }
      );
    }
    if (
      images.length > MAX_IMAGE_COUNT ||
      images.some((file) => file.size === 0 || file.size > MAX_IMAGE_BYTES) ||
      (video && (video.size === 0 || video.size > MAX_VIDEO_BYTES))
    ) {
      return NextResponse.json(
        {
          detail:
            "Images must be 1 byte–12 MB (maximum 8); video must be 1 byte–60 MB."
        },
        { status: 413 }
      );
    }
    const totalBytes =
      images.reduce((sum, file) => sum + file.size, 0) + (video?.size ?? 0);
    if (totalBytes > MAX_TOTAL_UPLOAD_BYTES) {
      return NextResponse.json(
        { detail: "Total upload size must not exceed 60 MB." },
        { status: 413 }
      );
    }

    const formData = new FormData();
    if (images.length === 1) {
      const image = images[0]!;
      formData.append("image", image, image.name);
    } else {
      for (const image of images) {
        formData.append("files", image, image.name);
      }
    }
    if (video) {
      formData.append("video", video, video.name);
    }
    const materialCategory = incoming.get("material_category");
    if (typeof materialCategory === "string" && materialCategory.trim()) {
      formData.append("material_category", materialCategory.trim());
    }
    const dimensions = incoming.get("dimensions");
    if (typeof dimensions === "string" && dimensions.trim()) {
      if (dimensions.length > 1024) {
        return NextResponse.json(
          { detail: "Physical dimensions payload is too large." },
          { status: 413 }
        );
      }
      formData.append("dimensions", dimensions.trim());
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 180_000);
    let upstream: Response;
    try {
      upstream = await fetch(pipelineUrl(), {
        method: "POST",
        body: formData,
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal
      });
    } finally {
      clearTimeout(timeout);
    }

    const body = await upstream.text();
    return new Response(body, {
      status: upstream.status,
      headers: {
        "Content-Type":
          upstream.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store"
      }
    });
  } catch (error) {
    const detail =
      error instanceof Error && error.name === "AbortError"
        ? "The asset pipeline timed out."
        : "The asset pipeline is currently unavailable.";
    console.error("Pipeline proxy failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json({ detail }, { status: 502 });
  }
}
