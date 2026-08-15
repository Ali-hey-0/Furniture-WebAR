import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MarkerARViewer } from "@/components/ar/MarkerARViewer";
import { encodeManifestPayload } from "@/lib/shareManifest";
import type { ConfiguratorManifest } from "@/lib/types";

const runtimeMocks = vi.hoisted(() => ({
  dispose: vi.fn(),
  rotateBy: vi.fn(),
  start: vi.fn()
}));

vi.mock("@/lib/arConstants", () => ({
  ARJS_HIRO_IMAGE_URL: "/vendor/arjs/data/images/hiro.png",
  MARKER_SIZE_METRES: 0.18
}));

vi.mock("@/lib/arjsRuntime", () => ({
  startMarkerARSession: runtimeMocks.start
}));

const manifest: ConfiguratorManifest = {
  model_id: "marker-chair-01",
  geometry_url: "https://assets.example/chair.glb",
  dimensions: {
    width_m: 0.5,
    height_m: 1.4,
    depth_m: 0.4
  },
  zones: {
    zone_body: {
      albedo_url: "https://assets.example/chair-albedo.ktx2",
      normal_url: "https://assets.example/chair-normal.ktx2",
      orm_url: "https://assets.example/chair-orm.ktx2"
    }
  },
  payload_size_mb: 2.1,
  qa_passed: true
};

describe("MarkerARViewer", () => {
  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders a responsive Persian setup flow without starting the camera", async () => {
    render(
      <MarkerARViewer
        modelId={manifest.model_id}
        encodedManifest={encodeManifestPayload(manifest)}
      />
    );

    expect(
      await screen.findByRole("heading", { name: "نمایش با نشانگر فیزیکی" })
    ).toBeInTheDocument();
    expect(screen.getByAltText("نشانگر Hiro برای واقعیت افزوده")).toHaveAttribute(
      "src",
      "/vendor/arjs/data/images/hiro.png"
    );
    expect(
      screen.getByRole("link", { name: "دریافت نشانگر A4" })
    ).toHaveAttribute("href", "/ar/marker");
    expect(runtimeMocks.start).not.toHaveBeenCalled();
  });

  it("starts camera tracking only after explicit user action and disposes it", async () => {
    runtimeMocks.start.mockImplementation(async (options) => {
      options.onTrackingChange?.(true);
      return {
        dispose: runtimeMocks.dispose,
        rotateBy: runtimeMocks.rotateBy
      };
    });
    const { unmount } = render(
      <MarkerARViewer
        modelId={manifest.model_id}
        encodedManifest={encodeManifestPayload(manifest)}
      />
    );

    fireEvent.click(
      await screen.findByRole("button", { name: "شروع دوربین" })
    );
    await waitFor(() => expect(runtimeMocks.start).toHaveBeenCalledTimes(1));
    expect(
      await screen.findByText("نشانگر متصل است")
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "چرخاندن مدل به راست" })
    );
    expect(runtimeMocks.rotateBy).toHaveBeenCalledWith(Math.PI / 8);
    unmount();
    expect(runtimeMocks.dispose).toHaveBeenCalled();
  });
});
