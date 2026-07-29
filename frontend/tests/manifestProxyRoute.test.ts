import { afterEach, describe, expect, it, vi } from "vitest";
import { GET } from "@/app/api/models/[modelId]/manifest/route";

describe("mobile manifest proxy", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("fetches the backend manifest without exposing loopback in the QR URL", async () => {
    vi.stubEnv("API_URL", "https://api.example.com");
    let requestedUrl = "";
    const upstream = vi.fn(
      async (input: RequestInfo | URL) => {
        requestedUrl = String(input);
        return (
        new Response('{"model_id":"model-1234"}', {
          status: 200,
          headers: { "Content-Type": "application/json" }
        })
        );
      }
    );
    vi.stubGlobal("fetch", upstream);

    const response = await GET(
      new Request("https://viewer.example/api/models/model-1234/manifest"),
      { params: Promise.resolve({ modelId: "model-1234" }) }
    );

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ model_id: "model-1234" });
    expect(upstream).toHaveBeenCalledOnce();
    expect(requestedUrl).toBe(
      "https://api.example.com/api/v1/pipeline/manifests/model-1234"
    );
  });

  it("rejects unsafe model identifiers before making a request", async () => {
    const upstream = vi.fn();
    vi.stubGlobal("fetch", upstream);

    const response = await GET(
      new Request("https://viewer.example/api/models/bad/manifest"),
      { params: Promise.resolve({ modelId: "../bad" }) }
    );

    expect(response.status).toBe(400);
    expect(upstream).not.toHaveBeenCalled();
  });

  it("serves the bundled offline manifest without a backend round trip", async () => {
    const upstream = vi.fn();
    vi.stubGlobal("fetch", upstream);

    const response = await GET(
      new Request(
        "https://viewer.example/api/models/offline-fallback-sofa/manifest"
      ),
      {
        params: Promise.resolve({
          modelId: "offline-fallback-sofa"
        })
      }
    );
    const body = (await response.json()) as {
      model_id: string;
      geometry_url: string;
    };

    expect(response.status).toBe(200);
    expect(body.model_id).toBe("offline-fallback-sofa");
    expect(body.geometry_url).toBe("/mocks/fallback_sofa.glb");
    expect(upstream).not.toHaveBeenCalled();
  });
});
