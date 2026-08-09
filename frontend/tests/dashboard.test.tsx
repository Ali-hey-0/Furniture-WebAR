import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ConfiguratorDashboard from "@/app/page";
import type { ConfiguratorManifest } from "@/lib/types";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

const { processImageMock, processFilesMock } = vi.hoisted(() => ({
  processImageMock: vi.fn(),
  processFilesMock: vi.fn()
}));

vi.mock("@/lib/apiClient", () => ({
  pipelineApiClient: {
    processImage: processImageMock,
    processFiles: processFilesMock
  }
}));

vi.mock("@/components/canvas/Viewer3D", () => ({
  Viewer3D: () => <div data-testid="viewer" />
}));

const manifest: ConfiguratorManifest = {
  model_id: "drop-model",
  geometry_url: "/mocks/fallback_sofa.glb",
  dimensions: { width_m: 2.2, height_m: 0.9, depth_m: 0.95 },
  zones: {
    zone_body: {
      albedo_url: "/materials/oat/albedo.svg",
      normal_url: "/materials/common/normal.svg",
      orm_url: "/materials/oat/orm.svg"
    }
  },
  payload_size_mb: 0.1,
  qa_passed: true
};

function dragEvent(type: "dragover" | "dragleave" | "drop", file?: File) {
  const event = new Event(type, { bubbles: true, cancelable: true });
  Object.defineProperty(event, "dataTransfer", {
    value: {
      files: file ? [file] : [],
      dropEffect: "none"
    }
  });
  return {
    event,
    preventDefault: vi.spyOn(event, "preventDefault"),
    stopPropagation: vi.spyOn(event, "stopPropagation")
  };
}

function fillDimensions() {
  fireEvent.change(screen.getByRole("spinbutton", { name: "طول" }), {
    target: { value: "220" }
  });
  fireEvent.change(screen.getByRole("spinbutton", { name: "عرض" }), {
    target: { value: "128" }
  });
  fireEvent.change(screen.getByRole("spinbutton", { name: "ارتفاع" }), {
    target: { value: "94" }
  });
}

describe("ConfiguratorDashboard file drop", () => {
  beforeEach(() => {
    useConfiguratorStore.getState().reset();
    window.localStorage.clear();
    delete document.documentElement.dataset.theme;
    processImageMock.mockReset();
    processFilesMock.mockReset();
    processImageMock.mockResolvedValue({
      manifest,
      source: "backend"
    });
    processFilesMock.mockResolvedValue({
      manifest,
      source: "backend"
    });
  });

  it("prevents browser navigation and processes a supported dropped file", async () => {
    render(<ConfiguratorDashboard />);
    fillDimensions();
    const dropZone = screen.getByRole("button", {
      name: "بارگذاری تصویرها یا ویدئوی محصول با انتخاب یا کشیدن فایل"
    });

    const dragOver = dragEvent("dragover");
    fireEvent(dropZone, dragOver.event);
    expect(dragOver.preventDefault).toHaveBeenCalled();
    expect(dragOver.stopPropagation).toHaveBeenCalled();
    expect(dropZone).toHaveClass("is-dragging");

    const dragLeave = dragEvent("dragleave");
    fireEvent(dropZone, dragLeave.event);
    expect(dragLeave.preventDefault).toHaveBeenCalled();
    expect(dragLeave.stopPropagation).toHaveBeenCalled();

    const file = new File(["image"], "sofa.webp", { type: "image/webp" });
    const drop = dragEvent("drop", file);
    fireEvent(dropZone, drop.event);
    expect(drop.preventDefault).toHaveBeenCalled();
    expect(drop.stopPropagation).toHaveBeenCalled();

    await waitFor(() => expect(processImageMock).toHaveBeenCalledWith(file, expect.any(Object)));
  });

  it("rejects unsupported dropped extensions before the API call", async () => {
    render(<ConfiguratorDashboard />);
    const dropZone = screen.getByRole("button", {
      name: "بارگذاری تصویرها یا ویدئوی محصول با انتخاب یا کشیدن فایل"
    });
    const file = new File(["image"], "sofa.exe", { type: "image/png" });
    fireEvent(dropZone, dragEvent("drop", file).event);

    expect(
      await screen.findByText(/فرمت فایل پشتیبانی نمی‌شود/)
    ).toBeInTheDocument();
    expect(processImageMock).not.toHaveBeenCalled();
  });

  it("uploads multiple dropped views through the multi-file contract", async () => {
    render(<ConfiguratorDashboard />);
    fillDimensions();
    const dropZone = screen.getByRole("button", {
      name: "بارگذاری تصویرها یا ویدئوی محصول با انتخاب یا کشیدن فایل"
    });
    const first = new File(["one"], "front.jpg", { type: "image/jpeg" });
    const second = new File(["two"], "side.webp", { type: "image/webp" });
    const dropped = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(dropped, "dataTransfer", {
      value: { files: [first, second], dropEffect: "copy" }
    });

    fireEvent(dropZone, dropped);

    await waitFor(() =>
      expect(processFilesMock).toHaveBeenCalledWith(
        [first, second],
        expect.any(Object)
      )
    );
    expect(processImageMock).not.toHaveBeenCalled();
  });

  it("submits complete operator dimensions with the upload", async () => {
    render(<ConfiguratorDashboard />);
    fireEvent.change(screen.getByRole("spinbutton", { name: "طول" }), {
      target: { value: "220" }
    });
    fireEvent.change(screen.getByRole("spinbutton", { name: "عرض" }), {
      target: { value: "128" }
    });
    fireEvent.change(screen.getByRole("spinbutton", { name: "ارتفاع" }), {
      target: { value: "94" }
    });
    const dropZone = screen.getByRole("button", {
      name: "بارگذاری تصویرها یا ویدئوی محصول با انتخاب یا کشیدن فایل"
    });
    const file = new File(["image"], "sofa.jpg", {
      type: "image/jpeg"
    });

    fireEvent(dropZone, dragEvent("drop", file).event);

    await waitFor(() =>
      expect(processImageMock).toHaveBeenCalledWith(
        file,
        expect.objectContaining({
          dimensions: {
            length: 220,
            width: 128,
            height: 94,
            unit: "cm"
          }
        })
      )
    );
  });

  it("applies the selected theme immediately", async () => {
    render(<ConfiguratorDashboard />);

    fireEvent.click(
      screen.getByRole("button", { name: "فعال‌کردن پوسته تیره" })
    );

    await waitFor(() =>
      expect(document.documentElement.dataset.theme).toBe("dark")
    );
    expect(window.localStorage.getItem("arcore-theme")).toBe("dark");
  });
});
