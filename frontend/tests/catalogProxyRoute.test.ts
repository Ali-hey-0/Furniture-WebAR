import { afterEach, describe, expect, it, vi } from "vitest";
import { GET } from "@/app/api/models/route";

describe("stored product catalog proxy", () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
  });

  it("keeps the S3-backed catalog behind the same-origin frontend route", async () => {
    vi.stubEnv("API_URL", "https://api.example.com");
    let requestedUrl = "";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        requestedUrl = String(input);
        return new Response('{"items":[]}', {
          status: 200,
          headers: { "Content-Type": "application/json" }
        });
      })
    );

    const response = await GET(
      new Request("https://ar.example/api/models?limit=4")
    );

    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ items: [] });
    expect(requestedUrl).toBe(
      "https://api.example.com/api/v1/products?limit=4"
    );
  });
});
