import { afterEach, describe, expect, it, vi } from "vitest";
import {
  GET,
  HEAD,
  OPTIONS
} from "@/app/api/assets/[...path]/route";

describe("same-origin asset proxy", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("fetches a safe asset key from the configured public CDN", async () => {
    vi.stubEnv(
      "NEXT_PUBLIC_ASSET_URL",
      "https://arcore-assets-test.storage.c2.liara.site"
    );
    const upstream = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        expect(String(input)).toBe(
          "https://arcore-assets-test.storage.c2.liara.site/models/chair/model.glb"
        );
        expect(init?.headers).toEqual(
          new Headers({ Range: "bytes=0-10" })
        );
        return new Response(new Uint8Array([0x67, 0x6c, 0x54, 0x46]), {
          status: 206,
          headers: {
            "Content-Type": "model/gltf-binary",
            "Content-Length": "4",
            "Content-Range": "bytes 0-3/4",
            "Accept-Ranges": "bytes"
          }
        });
      }
    );
    vi.stubGlobal("fetch", upstream);

    const response = await GET(
      new Request(
        "https://ar.mezon-mahsa.ir/api/assets/models/chair/model.glb",
        { headers: { Range: "bytes=0-10" } }
      ),
      {
        params: Promise.resolve({
          path: ["models", "chair", "model.glb"]
        })
      }
    );

    expect(response.status).toBe(206);
    expect(response.headers.get("Content-Type")).toBe("model/gltf-binary");
    expect(response.headers.get("Access-Control-Allow-Origin")).toBe("*");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(
      new Uint8Array([0x67, 0x6c, 0x54, 0x46])
    );
  });

  it("supports HEAD and preflight without exposing unsafe paths", async () => {
    vi.stubEnv(
      "NEXT_PUBLIC_ASSET_URL",
      "https://arcore-assets-test.storage.c2.liara.site"
    );
    const upstream = vi.fn(
      async () =>
        new Response(null, {
          status: 200,
          headers: { "Content-Type": "model/vnd.usdz+zip" }
        })
    );
    vi.stubGlobal("fetch", upstream);

    const head = await HEAD(
      new Request(
        "https://ar.mezon-mahsa.ir/api/assets/models/chair/model.usdz"
      ),
      {
        params: Promise.resolve({
          path: ["models", "chair", "model.usdz"]
        })
      }
    );
    expect(head.status).toBe(200);
    expect(await head.text()).toBe("");

    const options = await OPTIONS();
    expect(options.status).toBe(204);
    expect(options.headers.get("Access-Control-Allow-Origin")).toBe("*");

    const unsafe = await GET(
      new Request("https://ar.mezon-mahsa.ir/api/assets/../secret"),
      { params: Promise.resolve({ path: ["..", "secret"] }) }
    );
    expect(unsafe.status).toBe(400);
    expect(upstream).toHaveBeenCalledOnce();
  });

  it("prefers the authenticated backend asset endpoint in production", async () => {
    vi.stubEnv("NEXT_PUBLIC_ASSET_URL", "https://public.example");
    vi.stubEnv("PIPELINE_API_URL", "http://backend:8000/api/v1/pipeline/process");
    const upstream = vi.fn(async (input: RequestInfo | URL) => {
      expect(String(input)).toBe(
        "http://backend:8000/api/v1/assets/models/chair/model.glb"
      );
      return new Response(new Uint8Array([0x67, 0x6c, 0x54, 0x46]), {
        status: 200,
        headers: { "Content-Type": "model/gltf-binary" }
      });
    });
    vi.stubGlobal("fetch", upstream);

    const response = await GET(
      new Request("https://ar.mezon-mahsa.ir/api/assets/models/chair/model.glb"),
      { params: Promise.resolve({ path: ["models", "chair", "model.glb"] }) }
    );

    expect(response.status).toBe(200);
    expect(upstream).toHaveBeenCalledOnce();
  });
});
