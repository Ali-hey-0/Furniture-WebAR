import { describe, expect, it, vi } from "vitest";
import { PipelineApiClient } from "@/lib/apiClient";
import type { UploadProgress } from "@/lib/types";

function manifest() {
  return {
    model_id: "pipeline-model-01",
    geometry_url: "https://assets.example/model.glb",
    usdz_url: "https://assets.example/model.usdz",
    dimensions: { width_m: 2.2, height_m: 0.9, depth_m: 0.95 },
    zones: {
      zone_body: {
        albedo_url: "https://assets.example/albedo.ktx2",
        normal_url: "https://assets.example/normal.ktx2",
        orm_url: "https://assets.example/orm.ktx2"
      }
    },
    payload_size_mb: 1.25,
    qa_passed: true
  };
}

class FakeXHR {
  status = 200;
  response: unknown = manifest();
  responseText = "";
  responseType: XMLHttpRequestResponseType = "";
  timeout = 0;
  upload = {
    onprogress: null as ((event: ProgressEvent) => void) | null
  };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;
  method = "";
  url = "";
  sentBody: Document | XMLHttpRequestBodyInit | null = null;

  open(method: string, url: string): void {
    this.method = method;
    this.url = url;
  }

  setRequestHeader(): void {}

  send(body?: Document | XMLHttpRequestBodyInit | null): void {
    this.sentBody = body ?? null;
  }
}

describe("PipelineApiClient", () => {
  it("loads reusable manifests from the same-origin product catalog", async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          items: [
            {
              manifest: manifest(),
              created_at: "2026-08-11T10:00:00+00:00",
              manifest_size_bytes: 512
            }
          ]
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      )
    );
    const client = new PipelineApiClient({
      catalogEndpoint: "/api/models",
      fetcher
    });

    const items = await client.listStoredModels(4);

    expect(items).toHaveLength(1);
    expect(items[0]?.manifest.model_id).toBe("pipeline-model-01");
    expect(fetcher).toHaveBeenCalledWith(
      "/api/models?limit=4",
      expect.objectContaining({ cache: "no-store" })
    );
  });

  it("derives production pipeline routes from NEXT_PUBLIC_API_URL", async () => {
    vi.stubEnv("NODE_ENV", "production");
    vi.stubEnv("NEXT_PUBLIC_API_URL", "https://api.mezon-mahsa.ir/");
    vi.stubEnv("NEXT_PUBLIC_PIPELINE_API_URL", "");

    const xhr = new FakeXHR();
    const client = new PipelineApiClient({
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fallbackLoader: async () => manifest()
    });
    const pending = client.processImage(
      new File(["image"], "chair.jpg", { type: "image/jpeg" })
    );
    xhr.onload?.();
    await expect(pending).resolves.toMatchObject({ source: "backend" });
    expect(xhr.url).toBe(
      "https://api.mezon-mahsa.ir/api/v1/pipeline/process"
    );
    vi.unstubAllEnvs();
  });

  it("converts a valid GLB into a bounded USDZ object URL", async () => {
    const createObjectUrl = vi.fn(() => "blob:generated-usdz");
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      value: createObjectUrl
    });
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          new Uint8Array([
            0x67, 0x6c, 0x54, 0x46, 0x02, 0x00, 0x00, 0x00,
            0x0c, 0x00, 0x00, 0x00
          ]),
          {
            status: 200,
            headers: { "Content-Type": "model/gltf-binary" }
          }
        )
      )
      .mockResolvedValueOnce(
        new Response(new Uint8Array([0x50, 0x4b, 0x03, 0x04]), {
          status: 200,
          headers: { "Content-Type": "model/vnd.usdz+zip" }
        })
      );
    const client = new PipelineApiClient({
      arExportEndpoint: "/api/ar/export-usdz",
      fetcher
    });

    await expect(
      client.createUsdzObjectUrl("https://assets.example/model.glb")
    ).resolves.toBe("blob:generated-usdz");
    expect(fetcher).toHaveBeenNthCalledWith(
      2,
      "/api/ar/export-usdz",
      expect.objectContaining({ method: "POST" })
    );
    expect(createObjectUrl).toHaveBeenCalledOnce();
  });

  it("uploads the expected multipart contract and reports progress", async () => {
    const xhr = new FakeXHR();
    const progress: UploadProgress[] = [];
    const fallbackLoader = vi.fn(async () => manifest());
    const client = new PipelineApiClient({
      endpoint: "http://127.0.0.1:8000/api/v1/pipeline/process",
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fallbackLoader
    });
    const file = new File(["image"], "sofa.jfif", {
      type: "image/jfif"
    });

    const pending = client.processImage(file, {
      dimensions: {
        length: 220,
        width: 128,
        height: 94,
        unit: "cm"
      },
      onProgress: (event) => progress.push(event)
    });
    xhr.upload.onprogress?.({
      lengthComputable: true,
      loaded: 5,
      total: 10
    } as ProgressEvent);
    xhr.onload?.();
    const result = await pending;

    expect(result.source).toBe("backend");
    expect(result.manifest.model_id).toBe("pipeline-model-01");
    expect(fallbackLoader).not.toHaveBeenCalled();
    expect(xhr.method).toBe("POST");
    expect(xhr.url).toBe(
      "http://127.0.0.1:8000/api/v1/pipeline/process"
    );
    expect(xhr.sentBody).toBeInstanceOf(FormData);
    const uploadedImage = (xhr.sentBody as FormData).get("image");
    expect(uploadedImage).toBeInstanceOf(File);
    expect((uploadedImage as File).type).toBe("image/jpeg");
    expect((xhr.sentBody as FormData).get("dimensions")).toBe(
      JSON.stringify({
        length: 220,
        width: 128,
        height: 94,
        unit: "cm"
      })
    );
    expect(progress.at(-1)).toMatchObject({
      phase: "complete",
      percent: 100
    });
  });

  it("polls an accepted asynchronous pipeline job until completion", async () => {
    const xhr = new FakeXHR();
    xhr.status = 202;
    xhr.response = {
      job_id: "job_0123456789abcdef0123456789abcdef",
      status: "processing",
      created_at: "2026-07-28T12:00:00Z"
    };
    const fetcher = vi.fn<typeof fetch>(async () =>
      new Response(
        JSON.stringify({
          job_id: "job_0123456789abcdef0123456789abcdef",
          status: "completed",
          created_at: "2026-07-28T12:00:00Z",
          updated_at: "2026-07-28T12:00:01Z",
          progress: {
            stage: "completed",
            percent: 100,
            message: "manifest ready"
          },
          manifest: manifest()
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" }
        }
      )
    );
    const client = new PipelineApiClient({
      endpoint: "https://api.example/api/v1/pipeline/process",
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fetcher,
      fallbackLoader: async () => manifest()
    });

    const pending = client.processImage(
      new File(["image"], "sofa.jpg", { type: "image/jpeg" })
    );
    xhr.onload?.();

    await expect(pending).resolves.toMatchObject({
      source: "backend",
      manifest: { model_id: "pipeline-model-01" }
    });
    expect(fetcher).toHaveBeenCalledWith(
      "https://api.example/api/v1/pipeline/jobs/job_0123456789abcdef0123456789abcdef",
      expect.objectContaining({ cache: "no-store" })
    );
  });

  it("publishes configured material overrides before AR sharing", async () => {
    const fetcher = vi.fn<typeof fetch>(async () =>
      new Response(
        JSON.stringify({
          model_id: "baked_0123456789abcdef01234567",
          geometry_url: "https://assets.example/baked.glb",
          usdz_url: "https://assets.example/baked.usdz",
          manifest: {
            ...manifest(),
            model_id: "baked_0123456789abcdef01234567",
            geometry_url: "https://assets.example/baked.glb",
            usdz_url: "https://assets.example/baked.usdz"
          }
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" }
        }
      )
    );
    const client = new PipelineApiClient({
      bakeEndpoint: "/api/ar/bake-configured-asset",
      fetcher
    });

    const result = await client.bakeConfiguredAsset("pipeline-model-01", {
      zone_body: { color: "#8b5e3c" }
    });

    expect(result.model_id).toMatch(/^baked_/);
    expect(fetcher).toHaveBeenCalledWith(
      "/api/ar/bake-configured-asset",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          model_id: "pipeline-model-01",
          zones: { zone_body: { color: "#8b5e3c" } }
        })
      })
    );
  });

  it("uses repeatable files and video fields for multi-view uploads", async () => {
    const xhr = new FakeXHR();
    const client = new PipelineApiClient({
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fallbackLoader: async () => manifest()
    });
    const files = [
      new File(["front"], "front.jpg", { type: "image/jpeg" }),
      new File(["side"], "side.webp", { type: "image/webp" }),
      new File(["video"], "orbit.webm", { type: "video/webm" })
    ];

    const pending = client.processFiles(files);
    xhr.onload?.();
    await expect(pending).resolves.toMatchObject({ source: "backend" });

    const body = xhr.sentBody as FormData;
    expect(body.get("image")).toBeNull();
    expect(body.getAll("files")).toHaveLength(2);
    expect(body.get("video")).toBeInstanceOf(File);
    expect((body.get("video") as File).name).toBe("orbit.webm");
  });

  it.each([400, 422, 500, 503])(
    "falls back to the local manifest after HTTP %s",
    async (status) => {
      const xhr = new FakeXHR();
      xhr.status = status;
      const fallbackLoader = vi.fn(async () => manifest());
      const client = new PipelineApiClient({
        xhrFactory: () => xhr as unknown as XMLHttpRequest,
        fallbackLoader
      });

      const pending = client.processImage(
        new File(["image"], "sofa.png", { type: "image/png" })
      );
      xhr.onload?.();
      const result = await pending;

      expect(result.source).toBe("fallback");
      expect(result.warning).toContain("پیش‌نمایش محلی");
      expect(fallbackLoader).toHaveBeenCalledOnce();
    }
  );

  it("does not replace a production failure with the offline furniture model", async () => {
    vi.stubEnv("NEXT_PUBLIC_ENABLE_LOCAL_FALLBACK", "false");
    const xhr = new FakeXHR();
    xhr.status = 502;
    const client = new PipelineApiClient({
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fallbackLoader: async () => manifest()
    });

    const pending = client.processImage(
      new File(["image"], "chair.png", { type: "image/png" })
    );
    xhr.onload?.();

    await expect(pending).rejects.toThrow();
    vi.unstubAllEnvs();
  });

  it("falls back after a network failure without rejecting", async () => {
    const xhr = new FakeXHR();
    const client = new PipelineApiClient({
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fallbackLoader: async () => manifest()
    });

    const pending = client.processImage(
      new File(["image"], "sofa.jpg", { type: "image/jpeg" })
    );
    xhr.onerror?.();

    await expect(pending).resolves.toMatchObject({
      source: "fallback"
    });
  });

  it("loads the configured fallback manifest through the fetch adapter", async () => {
    const xhr = new FakeXHR();
    const fetcher = vi.fn<typeof fetch>(async () =>
      new Response(JSON.stringify(manifest()), {
        status: 200,
        headers: { "Content-Type": "application/json" }
      })
    );
    const client = new PipelineApiClient({
      fallbackManifestUrl: "/mocks/fallback_manifest.json",
      xhrFactory: () => xhr as unknown as XMLHttpRequest,
      fetcher
    });

    const pending = client.processImage(
      new File(["image"], "sofa.jpg", { type: "image/jpeg" })
    );
    xhr.onerror?.();

    await expect(pending).resolves.toMatchObject({ source: "fallback" });
    expect(fetcher).toHaveBeenCalledWith(
      "/mocks/fallback_manifest.json",
      expect.objectContaining({ cache: "no-store" })
    );
  });
});
