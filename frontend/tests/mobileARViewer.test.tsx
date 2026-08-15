import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeAll, describe, expect, it, vi } from "vitest";
import { MobileARViewer } from "@/components/ar/MobileARViewer";
import { encodeManifestPayload } from "@/lib/shareManifest";
import type { ConfiguratorManifest } from "@/lib/types";

const manifest: ConfiguratorManifest = {
  model_id: "mobile-sofa-01",
  geometry_url: "/mocks/fallback_triangle.glb",
  usdz_url: "/mocks/fallback_sofa.usdz",
  dimensions: {
    width_m: 2.2,
    height_m: 0.86,
    depth_m: 0.94
  },
  geometry_provenance: {
    provider: "local-fallback",
    fallback_used: true,
    source_count: 1,
    provider_errors: ["provider unavailable"]
  },
  zones: {
    zone_body: {
      albedo_url: "/materials/terracotta/albedo.svg",
      normal_url: "/materials/common/normal.svg",
      orm_url: "/materials/terracotta/orm.svg"
    }
  },
  payload_size_mb: 0.02,
  qa_passed: true
};

describe("MobileARViewer", () => {
  beforeAll(() => {
    if (!customElements.get("model-viewer")) {
      customElements.define("model-viewer", class extends HTMLElement {});
    }
  });

  it("loads the offline sofa locally without calling the backend", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const { container } = render(
      <MobileARViewer modelId="offline-fallback-sofa" />
    );

    const viewer = await waitFor(() => {
      const element = container.querySelector("model-viewer");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });

    expect(viewer).toHaveAttribute("src", "/mocks/fallback_sofa.glb");
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("renders a metric-locked Persian model-viewer experience", async () => {
    const { container } = render(
      <MobileARViewer
        modelId={manifest.model_id}
        encodedManifest={encodeManifestPayload(manifest)}
      />
    );

    const viewer = await waitFor(() => {
      const element = container.querySelector("model-viewer");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    expect(viewer).toHaveAttribute(
      "ar-modes",
      "webxr scene-viewer quick-look"
    );
    expect(viewer).toHaveAttribute("ar-scale", "fixed");
    expect(viewer).toHaveAttribute("ar-placement", "floor");
    expect(viewer).toHaveAttribute("scale", "1 1 1");

    fireEvent.load(viewer);
    expect(await screen.findByText("۲٫۲۰ متر")).toBeInTheDocument();
    expect(
      screen.getByText(/این مدل، پیش‌نمایش جایگزین است/)
    ).toBeInTheDocument();
    expect(
      await screen.findByRole("button", {
        name: "قرار دادن در فضای من"
      })
    ).toBeEnabled();
    expect(
      screen.getByRole("link", { name: "نمایش با نشانگر" })
    ).toHaveAttribute("href", expect.stringContaining("/marker?manifest="));
  });

  it("offers marker AR when native AR is unavailable", async () => {
    const { container } = render(
      <MobileARViewer
        modelId={manifest.model_id}
        encodedManifest={encodeManifestPayload(manifest)}
      />
    );

    const viewer = await waitFor(() => {
      const element = container.querySelector("model-viewer");
      expect(element).not.toBeNull();
      return element as HTMLElement;
    });
    Object.defineProperty(viewer, "canActivateAR", {
      configurable: true,
      value: false
    });
    fireEvent.load(viewer);

    expect(
      await screen.findByText(/این گوشی از ARCore\/WebXR پشتیبانی نمی‌کند/)
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "AR مستقیم روی این گوشی فعال نیست"
      })
    ).toBeDisabled();
    expect(
      screen.getByRole("link", { name: "نمایش با نشانگر" })
    ).toBeInTheDocument();
  });

  it("rejects a shared manifest for a different route model", async () => {
    render(
      <MobileARViewer
        modelId="different-model"
        encodedManifest={encodeManifestPayload(manifest)}
      />
    );

    expect(
      await screen.findByText("نمای واقعیت افزوده باز نشد")
    ).toBeInTheDocument();
    expect(
      screen.getByText("شناسهٔ پیوند با مانیفست مدل یکسان نیست.")
    ).toBeInTheDocument();
  });
});
