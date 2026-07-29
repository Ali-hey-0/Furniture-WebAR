import React from "react";
import { act, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ConfiguratorManifest } from "@/lib/types";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

const fiberHarness = vi.hoisted(() => ({
  state: null as {
    camera: unknown;
    size: { width: number; height: number };
    gl: {
      domElement: HTMLCanvasElement;
      toneMapping: number;
      outputColorSpace: string;
      shadowMap: { enabled: boolean; type: number };
      info: { memory: { geometries: number; textures: number } };
      resetState: ReturnType<typeof vi.fn>;
    };
    invalidate: ReturnType<typeof vi.fn>;
  } | null
}));

vi.mock("@react-three/fiber", async () => {
  const ReactModule = await import("react");
  const ThreeModule = await import("three");
  const canvas = document.createElement("canvas");
  fiberHarness.state = {
    camera: new ThreeModule.PerspectiveCamera(36, 16 / 9, 0.1, 100),
    size: { width: 1280, height: 720 },
    gl: {
      domElement: canvas,
      toneMapping: 0,
      outputColorSpace: "",
      shadowMap: { enabled: false, type: 0 },
      info: { memory: { geometries: 2, textures: 3 } },
      resetState: vi.fn()
    },
    invalidate: vi.fn()
  };

  return {
    Canvas: ({
      children,
      onCreated
    }: {
      children: React.ReactNode;
      onCreated?: (state: typeof fiberHarness.state) => void;
    }) => {
      onCreated?.(fiberHarness.state);
      return ReactModule.createElement(
        "div",
        { "data-testid": "r3f-canvas" },
        children
      );
    },
    useThree: (selector: (state: NonNullable<typeof fiberHarness.state>) => unknown) =>
      selector(fiberHarness.state!),
    useFrame: vi.fn()
  };
});

vi.mock("@react-three/drei/core/OrbitControls.js", () => ({
  OrbitControls: () => <div data-testid="orbit-controls" />
}));

vi.mock("@react-three/drei/core/Progress.js", () => ({
  useProgress: () => ({ active: false, progress: 100, item: "" })
}));

vi.mock("@/components/canvas/ModelZone", () => ({
  ModelZone: () => <div data-testid="model-zone" />
}));

vi.mock("@/components/canvas/StudioEnvironment", () => ({
  StudioEnvironment: () => <div data-testid="studio-environment" />
}));

import {
  computeCameraFitDistance,
  Viewer3D
} from "@/components/canvas/Viewer3D";

const manifest: ConfiguratorManifest = {
  model_id: "viewer-test",
  geometry_url: "/models/viewer-test.glb",
  dimensions: { width_m: 2.2, height_m: 0.9, depth_m: 0.95 },
  zones: {
    zone_body: {
      albedo_url: "/maps/a.svg",
      normal_url: "/maps/n.svg",
      orm_url: "/maps/o.svg"
    }
  },
  payload_size_mb: 1.2,
  qa_passed: true
};

describe("Viewer3D", () => {
  beforeEach(() => {
    const originalConsoleError = console.error;
    vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      const isExpectedR3fHostWarning =
        typeof args[0] === "string" &&
        args[0].includes("tag <%s> is unrecognized") &&
        args[1] === "group";
      if (!isExpectedR3fHostWarning) {
        originalConsoleError(...args);
      }
    });
    useConfiguratorStore.getState().setManifest(manifest);
  });

  it("mounts the studio, model, controls, and performance UI", () => {
    render(<Viewer3D manifest={manifest} />);

    expect(
      screen.getByRole("region", {
        name: "نمایشگر سه‌بعدی تعاملی مبلمان"
      })
    ).toBeInTheDocument();
    expect(screen.getByTestId("r3f-canvas")).toBeInTheDocument();
    expect(screen.getByTestId("studio-environment")).toBeInTheDocument();
    expect(screen.getByTestId("model-zone")).toBeInTheDocument();
    expect(screen.getByTestId("orbit-controls")).toBeInTheDocument();
    expect(screen.getByLabelText("عملکرد پردازشگر سه‌بعدی")).toHaveTextContent(
      "1.20 / 5 MB"
    );
  });

  it("configures output color and tone mapping with the stable shadow path", () => {
    render(<Viewer3D manifest={manifest} />);

    expect(fiberHarness.state?.gl.toneMapping).not.toBe(0);
    expect(fiberHarness.state?.gl.outputColorSpace).not.toBe("");
    expect(fiberHarness.state?.gl.shadowMap.enabled).toBe(false);
  });

  it("fits a bounding sphere more conservatively on portrait viewports", () => {
    const verticalFov = (36 * Math.PI) / 180;
    const landscape = computeCameraFitDistance(2, verticalFov, 16 / 9);
    const portrait = computeCameraFitDistance(2, verticalFov, 9 / 16);

    expect(landscape).toBeGreaterThan(2);
    expect(portrait).toBeGreaterThan(landscape);
    expect(computeCameraFitDistance(0, verticalFov, 1)).toBe(4);
  });

  it("tracks WebGL context loss and restoration", () => {
    render(<Viewer3D manifest={manifest} />);
    const canvas = fiberHarness.state!.gl.domElement;

    act(() => {
      canvas.dispatchEvent(
        new Event("webglcontextlost", { cancelable: true })
      );
    });
    expect(
      useConfiguratorStore.getState().rendererMetrics.contextState
    ).toBe("lost");
    expect(useConfiguratorStore.getState().isLoading).toBe(true);

    act(() => {
      canvas.dispatchEvent(new Event("webglcontextrestored"));
    });
    expect(fiberHarness.state?.gl.resetState).toHaveBeenCalled();
    expect(
      useConfiguratorStore.getState().rendererMetrics.contextState
    ).toBe("ready");
    expect(useConfiguratorStore.getState().isLoading).toBe(false);
  });
});
