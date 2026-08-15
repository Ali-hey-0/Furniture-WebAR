"use client";

import Link from "next/link";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { loadMobileManifest } from "@/lib/mobileManifest";
import type { ConfiguratorManifest } from "@/lib/types";
import styles from "./MobileARViewer.module.css";

const MANIFEST_TIMEOUT_MS = 20_000;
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

interface ModelViewerRuntimeElement extends HTMLElement {
  canActivateAR?: boolean;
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
  const modelRetryTimerRef = useRef<number | null>(null);
  const [manifest, setManifest] = useState<ConfiguratorManifest | null>(
    initialManifest ?? null
  );
  const [runtimeReady, setRuntimeReady] = useState(false);
  const [modelReady, setModelReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [secureContext, setSecureContext] = useState(true);
  const [retryAttempt, setRetryAttempt] = useState(0);
  const [modelLoadAttempt, setModelLoadAttempt] = useState(0);
  const [nativeARAvailable, setNativeARAvailable] = useState<boolean | null>(
    null
  );
  const [arStatus, setArStatus] = useState("آماده‌سازی نمای سه‌بعدی");
  const markerViewerUrl = useMemo(() => {
    const path = `/ar/${encodeURIComponent(modelId)}/marker`;
    if (!encodedManifest) {
      return path;
    }
    return `${path}?${new URLSearchParams({
      manifest: encodedManifest
    }).toString()}`;
  }, [encodedManifest, modelId]);

  const handleModelLoad = useCallback(
    (event: Event) => {
      if (modelRetryTimerRef.current !== null) {
        window.clearTimeout(modelRetryTimerRef.current);
        modelRetryTimerRef.current = null;
      }
      setModelReady(true);
      const capability = (event.currentTarget as ModelViewerRuntimeElement)
        .canActivateAR;
      setNativeARAvailable(
        typeof capability === "boolean" ? capability : null
      );
      setArStatus("مدل آماده است؛ جای مناسب را انتخاب کنید.");
    },
    []
  );

  const handleModelError = useCallback(() => {
    setModelReady(false);
    if (modelLoadAttempt < MAX_MODEL_LOAD_ATTEMPTS) {
      modelRetryTimerRef.current = window.setTimeout(() => {
        setModelLoadAttempt((attempt) => attempt + 1);
      }, 750 * 2 ** modelLoadAttempt);
      return;
    }
    setError("فایل سه‌بعدی روی این دستگاه بارگذاری نشد.");
  }, [modelLoadAttempt]);

  const handleARStatus = useCallback((event: Event) => {
    const status = (event as ARStatusEvent).detail?.status;
    if (status === "session-started") {
      setArStatus("سطح زمین را به‌آرامی اسکن کنید.");
    } else if (status === "object-placed") {
      setArStatus("مبلمان با مقیاس واقعی در فضا قرار گرفت.");
    } else if (status === "failed") {
      setArStatus("اجرای AR ممکن نشد؛ پیش‌نمایش سه‌بعدی فعال است.");
    }
  }, []);

  const setViewerNode = useCallback(
    (node: HTMLElement | null) => {
      const previous = viewerRef.current;
      if (previous) {
        previous.removeEventListener("load", handleModelLoad);
        previous.removeEventListener("error", handleModelError);
        previous.removeEventListener("ar-status", handleARStatus);
      }
      viewerRef.current = node;
      if (node) {
        // A callback ref installs listeners during commit, before a cached GLB
        // can dispatch its load event.
        node.addEventListener("load", handleModelLoad);
        node.addEventListener("error", handleModelError);
        node.addEventListener("ar-status", handleARStatus);
      }
    },
    [handleARStatus, handleModelError, handleModelLoad]
  );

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
    if (modelRetryTimerRef.current !== null) {
      window.clearTimeout(modelRetryTimerRef.current);
      modelRetryTimerRef.current = null;
    }
    setNativeARAvailable(null);
    setSecureContext(
      window.isSecureContext ||
        window.location.hostname === "localhost" ||
        window.location.hostname === "127.0.0.1"
    );

    void loadMobileManifest({
      modelId,
      encodedManifest,
      initialManifest,
      baseUrl: window.location.href,
      assetBaseUrl: process.env.NEXT_PUBLIC_ASSET_URL,
      signal: controller.signal
    })
      .then((resolved) => {
        if (active) {
          setManifest(resolved);
        }
      })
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

  useEffect(
    () => () => {
      if (modelRetryTimerRef.current !== null) {
        window.clearTimeout(modelRetryTimerRef.current);
      }
    },
    []
  );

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
        ref={setViewerNode}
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
          disabled={
            !runtimeReady || !modelReady || nativeARAvailable === false
          }
        >
          {!modelReady
            ? "در حال آماده‌سازی مدل…"
            : nativeARAvailable === false
            ? "AR مستقیم روی این گوشی فعال نیست"
            : "قرار دادن در فضای من"}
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
        <nav className={styles.modeActions} aria-label="روش نمایش محصول">
          <span className={styles.activeMode}>نمای سه‌بعدی ۳۶۰°</span>
          <Link href={markerViewerUrl}>نمایش با نشانگر</Link>
        </nav>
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
        {nativeARAvailable === false ? (
          <p className={styles.compatibilityNotice} role="status">
            این گوشی از ARCore/WebXR پشتیبانی نمی‌کند. نمایش ۳۶۰ درجه فعال
            است؛ برای استفاده از دوربین، گزینهٔ «نمایش با نشانگر» را انتخاب
            کنید.
          </p>
        ) : null}
        <p className={styles.hint}>{arStatus}</p>
      </section>
    </main>
  );
}

export { MANIFEST_TIMEOUT_MS };
