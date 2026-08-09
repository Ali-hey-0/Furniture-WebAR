"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import {
  OFFLINE_FALLBACK_MANIFEST,
  OFFLINE_FALLBACK_MODEL_ID
} from "@/lib/fallbackManifest";
import { parseManifest } from "@/lib/manifestParser";
import {
  decodeManifestPayload,
  resolveManifestForMobile
} from "@/lib/shareManifest";
import type { ConfiguratorManifest } from "@/lib/types";
import styles from "./MobileARViewer.module.css";

const MANIFEST_TIMEOUT_MS = 8_000;
const MAX_MODEL_LOAD_ATTEMPTS = 3;

interface MobileARViewerProps {
  modelId: string;
  encodedManifest?: string;
  initialManifest?: ConfiguratorManifest;
}

interface ARStatusEvent extends Event {
  detail?: {
    status?: string;
  };
}

function manifestEndpoint(modelId: string): string {
  const configured = process.env.NEXT_PUBLIC_MANIFEST_API_URL?.trim();
  if (configured) {
    return configured.includes("{modelId}")
      ? configured.replace("{modelId}", encodeURIComponent(modelId))
      : `${configured.replace(/\/$/, "")}/${encodeURIComponent(modelId)}`;
  }
  return `/api/models/${encodeURIComponent(modelId)}/manifest`;
}

async function fetchManifest(
  modelId: string,
  signal: AbortSignal
): Promise<ConfiguratorManifest> {
  if (modelId === OFFLINE_FALLBACK_MODEL_ID) {
    return OFFLINE_FALLBACK_MANIFEST;
  }

  const response = await fetch(manifestEndpoint(modelId), {
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal
  });
  if (!response.ok) {
    throw new Error(
      response.status === 404
        ? "مدل سه‌بعدی این محصول پیدا نشد یا هنوز منتشر نشده است."
        : `دریافت اطلاعات مدل با خطای HTTP ${response.status} روبه‌رو شد.`
    );
  }
  const manifest = parseManifest((await response.json()) as unknown);
  if (manifest.model_id !== modelId) {
    throw new Error("شناسهٔ مانیفست با مسیر مدل یکسان نیست.");
  }
  return manifest;
}

async function installModelViewer(): Promise<void> {
  if (customElements.get("model-viewer")) {
    return;
  }

  await import("@google/model-viewer");
  await customElements.whenDefined("model-viewer");
}

function formatMetres(value: number): string {
  return `${new Intl.NumberFormat("fa-IR", {
    maximumFractionDigits: 2,
    minimumFractionDigits: 2
  }).format(value)} متر`;
}

function modelUrlForAttempt(url: string, attempt: number): string {
  if (attempt <= 0) {
    return url;
  }
  const parsed = new URL(url, window.location.href);
  parsed.searchParams.set("ar_retry", String(attempt));
  return parsed.toString();
}

export function MobileARViewer({
  modelId,
  encodedManifest,
  initialManifest
}: MobileARViewerProps) {
  const viewerRef = useRef<HTMLElement | null>(null);
  const [manifest, setManifest] = useState<ConfiguratorManifest | null>(
    initialManifest ?? null
  );
  const [runtimeReady, setRuntimeReady] = useState(false);
  const [modelReady, setModelReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secureContext, setSecureContext] = useState(true);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const [modelLoadAttempt, setModelLoadAttempt] = useState(0);
  const [arStatus, setArStatus] = useState("آماده‌سازی نمای سه‌بعدی");

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    let requestTimedOut = false;
    const timeoutId = window.setTimeout(() => {
      requestTimedOut = true;
      controller.abort();
    }, MANIFEST_TIMEOUT_MS);

    setError(null);
    setRuntimeReady(false);
    setModelReady(false);
    setModelLoadAttempt(0);
    setSecureContext(
      window.isSecureContext ||
        window.location.hostname === "localhost" ||
        window.location.hostname === "127.0.0.1"
    );

    try {
      if (encodedManifest) {
        const shared = decodeManifestPayload(encodedManifest);
        if (shared.model_id !== modelId) {
          throw new Error("شناسهٔ پیوند با مانیفست مدل یکسان نیست.");
        }
        setManifest(
          resolveManifestForMobile(
            shared,
            window.location.href,
            process.env.NEXT_PUBLIC_ASSET_URL
          )
        );
      } else if (initialManifest) {
        if (initialManifest.model_id !== modelId) {
          throw new Error("شناسهٔ مدل اولیه با مسیر درخواست یکسان نیست.");
        }
        setManifest(
          resolveManifestForMobile(
            initialManifest,
            window.location.href,
            process.env.NEXT_PUBLIC_ASSET_URL
          )
        );
      } else {
        void fetchManifest(modelId, controller.signal)
          .then((resolved) =>
            resolveManifestForMobile(
              resolved,
              window.location.href,
              process.env.NEXT_PUBLIC_ASSET_URL
            )
          )
          .then(setManifest)
          .catch((loadError: unknown) => {
            if (active) {
              setError(
                requestTimedOut
                  ? "دریافت مدل بیش از حد طول کشید. اتصال شبکه و سرور را بررسی و دوباره تلاش کنید."
                  : loadError instanceof Error
                  ? loadError.message
                  : "مانیفست مدل خوانده نشد."
              );
            }
          });
      }
    } catch (loadError) {
      setError(
        loadError instanceof Error
          ? loadError.message
          : "پیوند واقعیت افزوده معتبر نیست."
      );
    }

    void installModelViewer()
      .then(() => {
        if (active) {
          setRuntimeReady(true);
        }
      })
      .catch((runtimeError: unknown) => {
        if (active) {
          setError(
            runtimeError instanceof Error
              ? `موتور نمایش سه‌بعدی آماده نشد: ${runtimeError.message}`
              : "موتور واقعیت افزوده در دسترس نیست."
          );
        }
      });

    return () => {
      active = false;
      window.clearTimeout(timeoutId);
      controller.abort();
    };
  }, [encodedManifest, initialManifest, modelId, retryAttempt]);

  useEffect(() => {
    const viewer = viewerRef.current;
    if (!viewer) {
      return;
    }
    let retryTimer: number | undefined;
    const handleLoad = () => {
      setModelReady(true);
      setArStatus("مدل آماده است؛ جای مناسب را انتخاب کنید.");
    };
    const handleError = () => {
      setModelReady(false);
      if (modelLoadAttempt < MAX_MODEL_LOAD_ATTEMPTS) {
        retryTimer = window.setTimeout(() => {
          setModelLoadAttempt((attempt) => attempt + 1);
        }, 750 * 2 ** modelLoadAttempt);
        return;
      }
      setError("فایل سه‌بعدی روی این دستگاه بارگذاری نشد.");
    };
    const handleARStatus = (event: Event) => {
      const status = (event as ARStatusEvent).detail?.status;
      if (status === "session-started") {
        setArStatus("سطح زمین را به‌آرامی اسکن کنید.");
      } else if (status === "object-placed") {
        setArStatus("مبلمان با مقیاس واقعی در فضا قرار گرفت.");
      } else if (status === "failed") {
        setArStatus("اجرای AR ممکن نشد؛ پیش‌نمایش سه‌بعدی فعال است.");
      }
    };

    viewer.addEventListener("load", handleLoad);
    viewer.addEventListener("error", handleError);
    viewer.addEventListener("ar-status", handleARStatus);
    return () => {
      if (retryTimer !== undefined) {
        window.clearTimeout(retryTimer);
      }
      viewer.removeEventListener("load", handleLoad);
      viewer.removeEventListener("error", handleError);
      viewer.removeEventListener("ar-status", handleARStatus);
    };
  }, [manifest, modelLoadAttempt, runtimeReady]);

  if (error) {
    return (
      <main className={styles.shell}>
        <div className={styles.errorScreen}>
          <section className={styles.errorCard} role="alert">
            <h1>نمای واقعیت افزوده باز نشد</h1>
            <p>{error}</p>
            <div className={styles.errorActions}>
              <button
                type="button"
                onClick={() => {
                  setError(null);
                  setModelLoadAttempt(0);
                  setRetryAttempt((attempt) => attempt + 1);
                }}
              >
                تلاش دوباره
              </button>
              <Link href="/">بازگشت به پیکربندی</Link>
            </div>
          </section>
        </div>
      </main>
    );
  }

  if (!manifest) {
    return (
      <main className={styles.shell} aria-busy="true">
        <div className={styles.loading}>
          <div className={styles.loadingCard}>
            <div className={styles.spinner} aria-hidden="true" />
            <p>در حال دریافت مدل و ابعاد واقعی…</p>
          </div>
        </div>
      </main>
    );
  }

  return (
    <main className={styles.shell}>
      <model-viewer
        ref={viewerRef}
        className={styles.viewer}
        src={modelUrlForAttempt(manifest.geometry_url, modelLoadAttempt)}
        crossorigin="anonymous"
        ios-src={manifest.usdz_url}
        alt="پیش‌نمایش سه‌بعدی مبلمان در مقیاس واقعی"
        ar
        ar-modes="webxr scene-viewer quick-look"
        ar-scale="fixed"
        ar-placement="floor"
        camera-controls
        auto-rotate
        rotation-per-second="14deg"
        shadow-intensity="1.2"
        shadow-softness="0.8"
        exposure="1"
        environment-image="neutral"
        camera-orbit="35deg 68deg auto"
        min-camera-orbit="auto 20deg auto"
        max-camera-orbit="auto 90deg auto"
        scale="1 1 1"
        touch-action="none"
        xr-environment
        loading="eager"
        reveal="auto"
        interaction-prompt="auto"
      >
        <button
          className={styles.arButton}
          slot="ar-button"
          type="button"
          disabled={!runtimeReady || !modelReady}
        >
          {modelReady ? "قرار دادن در فضای من" : "در حال آماده‌سازی مدل…"}
        </button>
      </model-viewer>

      <header className={styles.topBar}>
        <div className={styles.identity}>
          <small>نمای واقعیت افزوده</small>
          <strong>{manifest.model_id}</strong>
        </div>
        <Link
          className={styles.backLink}
          href="/"
          aria-label="بازگشت به پیکربندی"
        >
          ←
        </Link>
      </header>

      <section className={styles.bottomPanel} aria-live="polite">
        <div className={styles.dimensionCard} aria-label="ابعاد واقعی مدل">
          <div className={styles.dimension}>
            <span>عرض</span>
            <strong>{formatMetres(manifest.dimensions.width_m)}</strong>
          </div>
          <div className={styles.dimension}>
            <span>ارتفاع</span>
            <strong>{formatMetres(manifest.dimensions.height_m)}</strong>
          </div>
          <div className={styles.dimension}>
            <span>عمق</span>
            <strong>{formatMetres(manifest.dimensions.depth_m)}</strong>
          </div>
        </div>
        {manifest.geometry_provenance?.fallback_used ? (
          <p className={styles.fallbackNotice} role="status">
            این مدل، پیش‌نمایش جایگزین است؛ ابعاد را پیش از سفارش نهایی بررسی
            کنید.
          </p>
        ) : null}
        {!secureContext ? (
          <p className={styles.securityNotice} role="status">
            پیش‌نمایش ۳۶۰ درجه فعال است؛ ورود به دوربین AR روی موبایل به
            دامنهٔ عمومی HTTPS نیاز دارد. نشانی HTTP شبکهٔ محلی فقط برای تست
            نمایش سه‌بعدی است.
          </p>
        ) : null}
        <p className={styles.hint}>{arStatus}</p>
      </section>
    </main>
  );
}

export { MANIFEST_TIMEOUT_MS };
