import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  ARLauncher,
  buildSceneViewerIntent,
  detectARPlatform
} from "@/components/ar/ARLauncher";
import {
  buildMobileViewerUrl,
  decodeManifestPayload,
  encodeManifestPayload,
  resolveManifestForMobile
} from "@/lib/shareManifest";
import type { ConfiguratorManifest } from "@/lib/types";

vi.mock("qrcode", () => ({
  toDataURL: vi.fn(async () => "data:image/png;base64,ZmFrZQ==")
}));

const manifest: ConfiguratorManifest = {
  model_id: "ar-model-01",
  geometry_url: "https://assets.example/model.glb",
  usdz_url: "https://assets.example/model.usdz",
  dimensions: {
    width_m: 2.2,
    height_m: 0.86,
    depth_m: 0.94
  },
  zones: {
    zone_body: {
      albedo_url: "https://assets.example/albedo.ktx2",
      normal_url: "https://assets.example/normal.ktx2",
      orm_url: "https://assets.example/orm.ktx2"
    }
  },
  payload_size_mb: 1.1,
  qa_passed: true
};

describe("AR platform contracts", () => {
  it("detects iOS, iPadOS, Android, and desktop devices", () => {
    expect(detectARPlatform({ userAgent: "Mozilla iPhone" })).toBe("ios");
    expect(
      detectARPlatform({
        userAgent: "Mozilla Macintosh",
        platform: "MacIntel",
        maxTouchPoints: 5
      })
    ).toBe("ios");
    expect(detectARPlatform({ userAgent: "Mozilla Android 15" })).toBe(
      "android"
    );
    expect(detectARPlatform({ userAgent: "Mozilla Windows" })).toBe(
      "desktop"
    );
  });

  it("constructs a fixed-scale Google Scene Viewer intent", () => {
    const intent = buildSceneViewerIntent(
      "https://assets.example/model.glb",
      "https://viewer.example/config",
      "Sofa 01"
    );

    expect(intent).toContain(
      "intent://arvr.google.com/scene-viewer/1.0?"
    );
    expect(intent).toContain("mode=ar_preferred");
    expect(intent).toContain("resizable=false");
    expect(intent).toContain(
      "package=com.google.android.googlequicksearchbox"
    );
    expect(intent).not.toContain("package=com.google.ar.core");
    expect(intent).toContain("S.browser_fallback_url=");
  });

  it("builds a short model-specific route while preserving legacy decoding", () => {
    const encoded = encodeManifestPayload(manifest);
    expect(decodeManifestPayload(encoded)).toEqual(manifest);
    const url = buildMobileViewerUrl(
      manifest,
      "https://viewer.example/configurator"
    );
    expect(new URL(url).pathname).toBe("/ar/ar-model-01");
    expect(new URL(url).search).toBe("");
    expect(url.length).toBeLessThan(80);
  });

  it("rewrites loopback assets to the phone-reachable LAN host", () => {
    const localManifest: ConfiguratorManifest = {
      ...manifest,
      geometry_url: "http://127.0.0.1:8000/static/models/model.glb",
      geometry_provenance: {
        provider: "local-fallback",
        fallback_used: true,
        source_count: 1,
        provider_errors: ["private upstream diagnostic"]
      },
      zones: {
        zone_body: {
          albedo_url: "http://localhost:8000/static/maps/albedo.ktx2",
          normal_url: "https://cdn.example/normal.ktx2",
          orm_url: "/materials/common/orm.svg"
        }
      }
    };

    const shared = resolveManifestForMobile(
      localManifest,
      "http://192.168.1.24:3000/"
    );
    expect(shared.geometry_url).toBe(
      "http://192.168.1.24:8000/static/models/model.glb"
    );
    expect(shared.zones.zone_body?.albedo_url).toBe(
      "http://192.168.1.24:8000/static/maps/albedo.ktx2"
    );
    expect(shared.zones.zone_body?.normal_url).toBe(
      "https://cdn.example/normal.ktx2"
    );
    expect(shared.zones.zone_body?.orm_url).toBe(
      "/materials/common/orm.svg"
    );
    expect(shared.geometry_provenance?.provider_errors).toEqual([]);
  });

  it("rewrites legacy Liara path-style assets for native AR launchers", () => {
    const legacyManifest: ConfiguratorManifest = {
      ...manifest,
      geometry_url:
        "https://storage.c2.liara.site/arcore-assets-test/models/model.glb",
      zones: {
        zone_body: {
          albedo_url:
            "https://storage.c2.liara.site/arcore-assets-test/maps/albedo.ktx2",
          normal_url:
            "https://storage.c2.liara.site/arcore-assets-test/maps/normal.ktx2",
          orm_url:
            "https://storage.c2.liara.site/arcore-assets-test/maps/orm.ktx2"
        }
      }
    };

    const shared = resolveManifestForMobile(
      legacyManifest,
      "https://ar.mezon-mahsa.ir/",
      "https://arcore-assets-test.storage.c2.liara.site"
    );
    expect(shared.geometry_url).toBe(
      "https://arcore-assets-test.storage.c2.liara.site/models/model.glb"
    );
    expect(shared.zones.zone_body?.albedo_url).toBe(
      "https://arcore-assets-test.storage.c2.liara.site/maps/albedo.ktx2"
    );
  });

  it("can route configured Liara assets through the same-origin proxy", () => {
    vi.stubEnv("NEXT_PUBLIC_ASSET_PROXY_ENABLED", "true");
    const shared = resolveManifestForMobile(
      {
        ...manifest,
        geometry_url:
          "https://arcore-assets-test.storage.c2.liara.site/models/model.glb",
        zones: {
          zone_body: {
            albedo_url:
              "https://arcore-assets-test.storage.c2.liara.site/maps/albedo.ktx2",
            normal_url:
              "https://arcore-assets-test.storage.c2.liara.site/maps/normal.ktx2",
            orm_url:
              "https://arcore-assets-test.storage.c2.liara.site/maps/orm.ktx2"
          }
        }
      },
      "https://ar.mezon-mahsa.ir/",
      "https://arcore-assets-test.storage.c2.liara.site"
    );

    expect(shared.geometry_url).toBe(
      "https://ar.mezon-mahsa.ir/api/assets/models/model.glb"
    );
    expect(shared.zones.zone_body?.albedo_url).toBe(
      "https://ar.mezon-mahsa.ir/api/assets/maps/albedo.ktx2"
    );
  });
});

describe("ARLauncher", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "userAgent", {
      configurable: true,
      value: "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
    });
    Object.defineProperty(navigator, "platform", {
      configurable: true,
      value: "Win32"
    });
    Object.defineProperty(navigator, "maxTouchPoints", {
      configurable: true,
      value: 0
    });
  });

  it("opens a desktop QR modal with a short model URL", async () => {
    render(<ARLauncher manifest={manifest} />);

    fireEvent.click(
      screen.getByRole("button", { name: /نمایش در فضای شما/i })
    );

    expect(
      screen.getByRole("dialog", {
        name: "اسکن کنید و در فضای خود ببینید"
      })
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByAltText("کد QR این پیکربندی مبلمان")
      ).toHaveAttribute("src", "data:image/png;base64,ZmFrZQ==")
    );
    expect(
      screen.getByRole("link", { name: "باز کردن نمای موبایل" })
    ).toHaveAttribute("href", "http://localhost:3000/ar/ar-model-01");
  });

  it("renders an Apple Quick Look rel=ar link on iOS", async () => {
    Object.defineProperty(navigator, "userAgent", {
      configurable: true,
      value: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"
    });
    render(<ARLauncher manifest={manifest} />);

    const link = await screen.findByRole("link", {
      name: /نمایش در فضای شما/i
    });
    expect(link).toHaveAttribute("rel", "ar");
    expect(link).toHaveAttribute(
      "href",
      "https://assets.example/model.usdz"
    );
  });
});
