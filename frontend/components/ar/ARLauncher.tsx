"use client";

import { useEffect, useMemo, useState } from "react";
import type { MouseEvent } from "react";
import { pipelineApiClient } from "@/lib/apiClient";
import {
  buildMobileViewerUrl,
  resolveManifestForMobile
} from "@/lib/shareManifest";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";
import type {
  ConfiguratorManifest,
  MaterialBakeOverrides
} from "@/lib/types";

export type ARPlatform = "ios" | "android" | "desktop";

export interface DeviceDescriptor {
  userAgent: string;
  platform?: string;
  maxTouchPoints?: number;
}

interface ARLauncherProps {
  manifest: ConfiguratorManifest;
  /**
   * Public origin or base URL reachable by the scanning phone. When omitted,
   * NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN and then the current origin are used.
   */
  mobileViewerUrl?: string;
}

export function detectARPlatform(device: DeviceDescriptor): ARPlatform {
  const userAgent = device.userAgent.toLowerCase();
  if (/iphone|ipad|ipod/.test(userAgent)) {
    return "ios";
  }
  if (
    device.platform === "MacIntel" &&
    (device.maxTouchPoints ?? 0) > 1
  ) {
    return "ios";
  }
  if (userAgent.includes("android")) {
    return "android";
  }
  return "desktop";
}

function absoluteUrl(url: string, baseUrl: string): string {
  return new URL(url, baseUrl).toString();
}

export function buildSceneViewerIntent(
  geometryUrl: string,
  fallbackUrl: string,
  title: string
): string {
  const query = new URLSearchParams({
    file: geometryUrl,
    mode: "ar_preferred",
    title,
    resizable: "false"
  });
  return (
    `intent://arvr.google.com/scene-viewer/1.0?${query.toString()}` +
    "#Intent;scheme=https;package=com.google.android.googlequicksearchbox;" +
    "action=android.intent.action.VIEW;" +
    `S.browser_fallback_url=${encodeURIComponent(fallbackUrl)};end;`
  );
}

export function ARLauncher({
  manifest,
  mobileViewerUrl
}: ARLauncherProps) {
  const [platform, setPlatform] = useState<ARPlatform>("desktop");
  const [modalOpen, setModalOpen] = useState(false);
  const [qrCode, setQrCode] = useState<string | null>(null);
  const [qrError, setQrError] = useState<string | null>(null);
  const [generatedUsdzUrl, setGeneratedUsdzUrl] = useState<string | null>(
    null
  );
  const [discoveredViewerOrigin, setDiscoveredViewerOrigin] = useState<
    string | null
  >(null);
  const [bakedManifest, setBakedManifest] =
    useState<ConfiguratorManifest | null>(null);
  const [baking, setBaking] = useState(false);
  const [bakeError, setBakeError] = useState<string | null>(null);
  const zoneMaterials = useConfiguratorStore((state) => state.zoneMaterials);
  const zoneColors = useConfiguratorStore((state) => state.zoneColors);

  const currentUrl =
    typeof window === "undefined"
      ? "http://localhost:3000/"
      : window.location.href;
  const effectiveManifest = bakedManifest ?? manifest;
  const materialOverrides = useMemo<MaterialBakeOverrides>(() => {
    const asHttpUrl = (value: string): string | null => {
      try {
        const parsed = new URL(value, currentUrl);
        return parsed.protocol === "http:" || parsed.protocol === "https:"
          ? parsed.toString()
          : null;
      } catch {
        return null;
      }
    };
    return Object.fromEntries(
      Object.keys(manifest.zones).flatMap((zoneName) => {
        const override: MaterialBakeOverrides[string] = {};
        const sourceMaps = manifest.zones[zoneName];
        const maps = zoneMaterials[zoneName];
        const color = zoneColors[zoneName];
        if (color && color.toLowerCase() !== "#ffffff") {
          override.color = color;
        }
        const albedoUrl =
          maps && (!sourceMaps || maps.albedo_url !== sourceMaps.albedo_url)
            ? asHttpUrl(maps.albedo_url)
            : null;
        const normalUrl =
          maps && (!sourceMaps || maps.normal_url !== sourceMaps.normal_url)
            ? asHttpUrl(maps.normal_url)
            : null;
        const ormUrl =
          maps && (!sourceMaps || maps.orm_url !== sourceMaps.orm_url)
            ? asHttpUrl(maps.orm_url)
            : null;
        if (albedoUrl) {
          override.albedo_url = albedoUrl;
        }
        if (normalUrl) {
          override.normal_url = normalUrl;
        }
        if (ormUrl) {
          override.orm_url = ormUrl;
        }
        return Object.keys(override).length > 0
          ? [[zoneName, override] as const]
          : [];
      })
    );
  }, [currentUrl, manifest.zones, zoneColors, zoneMaterials]);
  const requiresBake =
    manifest.model_id !== "offline-fallback-sofa" &&
    Object.keys(materialOverrides).length > 0;

  const viewerBaseUrl =
    mobileViewerUrl ??
    process.env.NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN?.trim() ??
    discoveredViewerOrigin ??
    new URL("/", currentUrl).toString();
  const mobileManifest = useMemo(
    () =>
      resolveManifestForMobile(
        effectiveManifest,
        viewerBaseUrl,
        process.env.NEXT_PUBLIC_ASSET_URL
      ),
    [effectiveManifest, viewerBaseUrl]
  );
  const viewerUrl = useMemo(
    () => buildMobileViewerUrl(mobileManifest, viewerBaseUrl),
    [mobileManifest, viewerBaseUrl]
  );
  const fallbackUsdzUrl = absoluteUrl(
    "/mocks/fallback_sofa.usdz",
    currentUrl
  );
  const usdzUrl = generatedUsdzUrl
    ? generatedUsdzUrl
    : absoluteUrl(mobileManifest.usdz_url ?? fallbackUsdzUrl, currentUrl);
  const geometryUrl = absoluteUrl(
    mobileManifest.geometry_url,
    viewerBaseUrl
  );
  const androidIntent = buildSceneViewerIntent(
    geometryUrl,
    viewerUrl,
    mobileManifest.model_id
  );

  const prepareForAR = async (): Promise<ConfiguratorManifest> => {
    if (!requiresBake || bakedManifest || baking) {
      return effectiveManifest;
    }
    setBaking(true);
    setBakeError(null);
    try {
      const baked = await pipelineApiClient.bakeConfiguredAsset(
        manifest.model_id,
        materialOverrides
      );
      setBakedManifest(baked.manifest);
      return baked.manifest;
    } catch (error) {
      const message =
        error instanceof Error
          ? error.message
          : "ساخت نسخهٔ مواد امکان‌پذیر نیست.";
      setBakeError(message);
      return manifest;
    } finally {
      setBaking(false);
    }
  };

  const handleNativeLaunch = (event: MouseEvent<HTMLAnchorElement>) => {
    if (!requiresBake || bakedManifest) {
      return;
    }
    event.preventDefault();
    void prepareForAR().then((prepared) => {
      const resolved = resolveManifestForMobile(
        prepared,
        viewerBaseUrl,
        process.env.NEXT_PUBLIC_ASSET_URL
      );
      const destination =
        platform === "ios"
          ? absoluteUrl(
              resolved.usdz_url ?? fallbackUsdzUrl,
              currentUrl
            )
          : buildSceneViewerIntent(
              absoluteUrl(resolved.geometry_url, viewerBaseUrl),
              buildMobileViewerUrl(resolved, viewerBaseUrl),
              resolved.model_id
            );
      window.location.assign(destination);
    });
  };

  useEffect(() => {
    setPlatform(
      detectARPlatform({
        userAgent: navigator.userAgent,
        platform: navigator.platform,
        maxTouchPoints: navigator.maxTouchPoints
      })
    );
  }, []);

  useEffect(() => {
    if (
      mobileViewerUrl ||
      process.env.NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN?.trim()
    ) {
      return;
    }
    const current = new URL(window.location.href);
    if (
      current.hostname !== "localhost" &&
      current.hostname !== "127.0.0.1" &&
      current.hostname !== "[::1]"
    ) {
      return;
    }
    const controller = new AbortController();
    void fetch("/api/ar/mobile-origin", {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return response.json() as Promise<{ origin?: unknown }>;
      })
      .then(({ origin }) => {
        if (typeof origin === "string") {
          const parsed = new URL(origin);
          if (parsed.protocol === "http:" || parsed.protocol === "https:") {
            setDiscoveredViewerOrigin(parsed.toString());
          }
        }
      })
      .catch(() => {
        // Current-origin sharing still works when opened via a LAN hostname.
      });
    return () => controller.abort();
  }, [mobileViewerUrl]);

  useEffect(() => {
    if (platform !== "ios" || mobileManifest.usdz_url) {
      setGeneratedUsdzUrl(null);
      return;
    }
    const controller = new AbortController();
    let active = true;
    let objectUrl: string | null = null;
    void pipelineApiClient
      .createUsdzObjectUrl(geometryUrl, controller.signal)
      .then((url) => {
        objectUrl = url;
        if (active) {
          setGeneratedUsdzUrl(url);
        }
      })
      .catch(() => {
        if (active) {
          setGeneratedUsdzUrl(null);
        }
      });
    return () => {
      active = false;
      controller.abort();
      if (objectUrl) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [geometryUrl, mobileManifest.usdz_url, platform]);

  useEffect(() => {
    if (!modalOpen) {
      return;
    }
    let active = true;
    setQrCode(null);
    setQrError(null);
    void import("qrcode")
      .then(({ toDataURL }) =>
        toDataURL(viewerUrl, {
          width: 384,
          margin: 4,
          errorCorrectionLevel: "H",
          color: {
            dark: "#000000",
            light: "#ffffff"
          }
        })
      )
      .then((dataUrl) => {
        if (active) {
          setQrCode(dataUrl);
        }
      })
      .catch(() => {
        if (active) {
          setQrError("ساخت کد QR در این مرورگر امکان‌پذیر نیست.");
        }
      });

    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setModalOpen(false);
      }
    };
    window.addEventListener("keydown", handleEscape);
    return () => {
      active = false;
      window.removeEventListener("keydown", handleEscape);
    };
  }, [modalOpen, viewerUrl]);

  const launchContent = (
    <>
      <img src="/icons/ar-cube.svg" alt="" width={24} height={24} />
      <span>
        <small>واقعیت افزوده بدون نصب</small>
        نمایش در فضای شما
      </span>
      <b aria-hidden="true">↗</b>
    </>
  );

  return (
    <section
      className="ar-launcher"
      aria-label="پیش‌نمایش واقعیت افزوده"
    >
      {platform === "ios" ? (
        <a
          className="ar-launch-button"
          rel="ar"
          href={usdzUrl}
          onClick={handleNativeLaunch}
        >
          {launchContent}
        </a>
      ) : platform === "android" ? (
        <a
          className="ar-launch-button"
          href={androidIntent}
          onClick={handleNativeLaunch}
        >
          {launchContent}
        </a>
      ) : (
        <button
          className="ar-launch-button"
          type="button"
          onClick={() => {
            setModalOpen(true);
            void prepareForAR();
          }}
        >
          {launchContent}
        </button>
      )}

      {modalOpen ? (
        <div
          className="ar-modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.currentTarget === event.target) {
              setModalOpen(false);
            }
          }}
        >
          <div
            className="ar-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="ar-modal-title"
          >
            <button
              className="ar-modal-close"
              type="button"
              aria-label="بستن کد QR واقعیت افزوده"
              onClick={() => setModalOpen(false)}
            >
              ×
            </button>
            <p className="eyebrow">ادامه در موبایل</p>
            <h2 id="ar-modal-title">
              اسکن کنید و در فضای خود ببینید
            </h2>
            <div className="qr-frame">
              {qrCode ? (
                <img
                  src={qrCode}
                  width={288}
                  height={288}
                  alt="کد QR این پیکربندی مبلمان"
                />
              ) : qrError ? (
                <p role="alert">{qrError}</p>
              ) : (
                <span
                  className="qr-loading"
                  aria-label="در حال ساخت کد QR"
                />
              )}
            </div>
            {baking ? (
              <p role="status">در حال آماده‌سازی نسخهٔ انتخاب‌شده برای AR…</p>
            ) : null}
            {bakeError ? (
              <p className="ar-fallback-warning" role="alert">
                امکان ذخیرهٔ تغییرات نبود؛ مدل اصلی نمایش داده می‌شود.
              </p>
            ) : null}
            <p>
              این پیوند کوتاه، مدل سه‌بعدی و ابعاد ثبت‌شدهٔ همین محصول را از
              سرور دریافت می‌کند و به حساب کاربری یا نصب برنامه نیاز ندارد.
            </p>
            <p className="ar-compatibility-note">
              در گوشی‌های فاقد ARCore، نمایش سه‌بعدی ۳۶۰ درجه و حالت دوربین
              مبتنی بر نشانگر در دسترس است.
            </p>
            {mobileManifest.geometry_provenance?.fallback_used ? (
              <p className="ar-fallback-warning" role="status">
                این QR مربوط به مدل نمایشی آفلاین است، نه محصول آپلودشده.
                پس از اتصال API تولید هندسه، برای هر محصول QR اختصاصی ساخته
                می‌شود.
              </p>
            ) : null}
            <a className="ar-mobile-link" href={viewerUrl}>
              باز کردن نمای موبایل
            </a>
          </div>
        </div>
      ) : null}
    </section>
  );
}
