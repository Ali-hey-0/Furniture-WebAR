"use client";

import { create } from "zustand";
import type {
  ConfiguratorManifest,
  MaterialMaps,
  RendererMetrics
} from "@/lib/types";

interface ConfiguratorState {
  manifest: ConfiguratorManifest | null;
  activeZone: string;
  zoneMaterials: Record<string, MaterialMaps>;
  zoneColors: Record<string, string>;
  theme: "light" | "dark";
  isLoading: boolean;
  loadingMessage: string;
  loadingProgress: number;
  rendererMetrics: RendererMetrics;
  setManifest: (manifest: ConfiguratorManifest | null) => void;
  setActiveZone: (zoneName: string) => void;
  swapZoneMaterial: (zoneName: string, maps: MaterialMaps) => void;
  setZoneColor: (zoneName: string, color: string) => void;
  setTheme: (theme: "light" | "dark") => void;
  toggleTheme: () => void;
  setLoadingState: (
    isLoading: boolean,
    message?: string,
    progress?: number
  ) => void;
  setRendererMetrics: (metrics: Partial<RendererMetrics>) => void;
  reset: () => void;
}

const INITIAL_METRICS: RendererMetrics = {
  fps: 0,
  geometries: 0,
  textures: 0,
  contextState: "ready"
};

const initialState = {
  manifest: null,
  activeZone: "zone_body",
  zoneMaterials: {},
  zoneColors: {},
  theme: "light" as const,
  isLoading: false,
  loadingMessage: "در حال آماده‌سازی فضای شما",
  loadingProgress: 0,
  rendererMetrics: INITIAL_METRICS
};

function assertMaterialMaps(maps: MaterialMaps): void {
  for (const [key, value] of Object.entries(maps)) {
    if (typeof value !== "string" || value.trim().length === 0) {
      throw new Error(`نقشه متریال ${key} معتبر نیست.`);
    }
  }
}

function assertHexColor(color: string): string {
  const normalized = color.trim().toLowerCase();
  if (!/^#[0-9a-f]{6}$/.test(normalized)) {
    throw new Error("رنگ باید به‌صورت کد شش‌رقمی هگزادسیمال باشد.");
  }
  return normalized;
}

export const useConfiguratorStore = create<ConfiguratorState>((set, get) => ({
  ...initialState,
  setManifest: (manifest) => {
    if (!manifest) {
      set({
        manifest: null,
        activeZone: "zone_body",
        zoneMaterials: {},
        zoneColors: {}
      });
      return;
    }

    const zoneNames = Object.keys(manifest.zones);
    const activeZone = Object.hasOwn(manifest.zones, "zone_body")
      ? "zone_body"
      : (zoneNames[0] ?? "zone_body");
    set({
      manifest,
      activeZone,
      // Provider-authored embedded PBR is the photoreal source of truth. Maps
      // enter this collection only after an explicit user override.
      zoneMaterials:
        manifest.material_mode === "embedded_pbr"
          ? {}
          : { ...manifest.zones },
      zoneColors: {}
    });
  },
  setActiveZone: (zoneName) => {
    const manifest = get().manifest;
    if (!manifest || !Object.hasOwn(manifest.zones, zoneName)) {
      throw new Error(`بخش متریال ناشناخته است: ${zoneName}`);
    }
    set({ activeZone: zoneName });
  },
  swapZoneMaterial: (zoneName, maps) => {
    const manifest = get().manifest;
    if (!manifest || !Object.hasOwn(manifest.zones, zoneName)) {
      throw new Error(`امکان به‌روزرسانی بخش ناشناخته وجود ندارد: ${zoneName}`);
    }
    assertMaterialMaps(maps);
    set((state) => ({
      zoneMaterials: {
        ...state.zoneMaterials,
        [zoneName]: { ...maps }
      }
    }));
  },
  setZoneColor: (zoneName, color) => {
    const manifest = get().manifest;
    if (!manifest || !Object.hasOwn(manifest.zones, zoneName)) {
      throw new Error(`امکان تغییر رنگ بخش ناشناخته وجود ندارد: ${zoneName}`);
    }
    set((state) => ({
      zoneColors: {
        ...state.zoneColors,
        [zoneName]: assertHexColor(color)
      }
    }));
  },
  setTheme: (theme) => set({ theme }),
  toggleTheme: () =>
    set((state) => ({ theme: state.theme === "light" ? "dark" : "light" })),
  setLoadingState: (isLoading, message, progress) =>
    set((state) => ({
      isLoading,
      loadingMessage: message ?? state.loadingMessage,
      loadingProgress:
        progress === undefined
          ? state.loadingProgress
          : Math.min(100, Math.max(0, progress))
    })),
  setRendererMetrics: (metrics) =>
    set((state) => ({
      rendererMetrics: { ...state.rendererMetrics, ...metrics }
    })),
  reset: () =>
    set({
      ...initialState,
      rendererMetrics: { ...INITIAL_METRICS }
    })
}));
