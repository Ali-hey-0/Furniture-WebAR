import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const DEFAULT_JOBS_URL =
  "http://127.0.0.1:8000/api/v1/pipeline/jobs";

function jobsUrl(jobId: string): string {
  const configured = process.env.PIPELINE_JOBS_API_URL ?? DEFAULT_JOBS_URL;
  const base = new URL(configured);
  if (!["http:", "https:"].includes(base.protocol)) {
    throw new Error("PIPELINE_JOBS_API_URL must use HTTP or HTTPS");
  }
  base.pathname = `${base.pathname.replace(/\/+$/, "")}/${encodeURIComponent(
    jobId
  )}`;
  return base.toString();
}

export async function GET(
  _request: Request,
  context: { params: Promise<{ jobId: string }> }
) {
  try {
    const { jobId } = await context.params;
    if (!/^job_[a-f0-9]{32}$/.test(jobId)) {
      return NextResponse.json({ detail: "Invalid job id." }, { status: 400 });
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 30_000);
    let upstream: Response;
    try {
      upstream = await fetch(jobsUrl(jobId), {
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
    console.error("Pipeline job proxy failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json(
      { detail: "The pipeline job service is currently unavailable." },
      { status: 502 }
    );
  }
}
