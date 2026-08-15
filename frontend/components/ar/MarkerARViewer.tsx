"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  ARJS_HIRO_IMAGE_URL,
  MARKER_SIZE_METRES
} from "@/lib/arConstants";
import {
  startMarkerARSession,
  type MarkerARSession
} from "@/lib/arjsRuntime";
import { loadMobileManifest } from "@/lib/mobileManifest";
import type { ConfiguratorManifest } from "@/lib/types";
import styles from "./MarkerARViewer.module.css";

const MANIFEST_TIMEOUT_MS = 20_000;

interface MarkerARViewerProps {
  modelId: string;
  encodedManifest?: string;
  initialManifest?: ConfiguratorManifest;
}

function formatCentimetres(valueMetres: number): string {
  return `${new Intl.NumberFormat("fa-IR", {
    maximumFractionDigits: 0
  }).format(valueMetres * 100)} سانتی‌متر`;
}

function routeWithManifest(
  path: string,
  encodedManifest?: string
): string {
  if (!encodedManifest) {
    return path;
  }
  const query = new URLSearchParams({ manifest: encodedManifest });
  return `${path}?${query.toString()}`;
}

export function MarkerARViewer({
  modelId,
  encodedManifest,
  initialManifest
}: MarkerARViewerProps) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const sessionRef = useRef<MarkerARSession | null>(null);
  const [manifest, setManifest] = useState<ConfiguratorManifest | null>(
    initialManifest ?? null
  );
  const [started, setStarted] = useState(false);
  const [runtimeAttempt, setRuntimeAttempt] = useState(0);
  const [tracking, setTracking] = useState(false);
  const [status, setStatus] = useState("برای شروع، نشانگر را آماده کنید.");
  const [scaleWarning, setScaleWarning] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const safeModelId = encodeURIComponent(modelId);
  const viewerUrl = useMemo(
    () => routeWithManifest(`/ar/${safeModelId}`, encodedManifest),
    [encodedManifest, safeModelId]
  );

  useEffect(() => {
    const controller = new AbortController();
    const timeoutId = window.setTimeout(
      () => controller.abort(),
      MANIFEST_TIMEOUT_MS
    );
    setError(null);
    void loadMobileManifest({
      modelId,
      encodedManifest,
      initialManifest,
      baseUrl: window.location.href,
      assetBaseUrl: process.env.NEXT_PUBLIC_ASSET_URL,
      signal: controller.signal
    })
      .then(setManifest)
      .catch((loadError: unknown) => {
        setError(
          controller.signal.aborted
            ? "دریافت مدل بیش از حد طول کشید. دوباره تلاش کنید."
            : loadError instanceof Error
            ? loadError.message
            : "مانیفست مدل خوانده نشد."
        );
      })
      .finally(() => window.clearTimeout(timeoutId));
    return () => {
      window.clearTimeout(timeoutId);
      controller.abort();
    };
  }, [encodedManifest, initialManifest, modelId]);

  useEffect(() => {
    const stage = stageRef.current;
    if (!started || !manifest || !stage) {
      return;
    }
    let active = true;
    setError(null);
    setTracking(false);
    setStatus("در حال آماده‌سازی دوربین و مدل…");
    setScaleWarning(null);
    void startMarkerARSession({
      container: stage,
      manifest,
      onTrackingChange: (isTracking) => {
        if (!active) {
          return;
        }
        setTracking(isTracking);
        setStatus(
          isTracking
            ? "نشانگر شناسایی شد؛ برای جابه‌جایی، برگه را حرکت دهید."
            : "دوربین را آرام به سمت تمام نشانگر بگیرید."
        );
      },
      onScaleWarning: (message) => {
        if (active) {
          setScaleWarning(message);
        }
      }
    })
      .then((session) => {
        if (!active) {
          session.dispose();
          return;
        }
        sessionRef.current = session;
        setStatus("دوربین آماده است؛ تمام قاب نشانگر را مقابل دوربین بگیرید.");
      })
      .catch((runtimeError: unknown) => {
        if (active) {
          setError(
            runtimeError instanceof Error
              ? runtimeError.message
              : "حالت واقعیت افزوده با نشانگر اجرا نشد."
          );
          setStatus("راه‌اندازی دوربین ناموفق بود.");
        }
      });

    return () => {
      active = false;
      sessionRef.current?.dispose();
      sessionRef.current = null;
      stage.replaceChildren();
    };
  }, [manifest, runtimeAttempt, started]);

  if (error && !started) {
    return (
      <main className={styles.shell}>
        <section className={styles.centerCard} role="alert">
          <h1>مدل آماده نشد</h1>
          <p>{error}</p>
          <Link className={styles.secondaryButton} href={viewerUrl}>
            بازگشت به نمای سه‌بعدی
          </Link>
        </section>
      </main>
    );
  }

  if (!manifest) {
    return (
      <main className={styles.shell} aria-busy="true">
        <section className={styles.centerCard}>
          <span className={styles.spinner} aria-hidden="true" />
          <p>در حال دریافت مدل…</p>
        </section>
      </main>
    );
  }

  if (!started) {
    return (
      <main className={styles.shell}>
        <section className={styles.setupCard}>
          <p className={styles.eyebrow}>سازگار با گوشی‌های فاقد ARCore</p>
          <h1>نمایش با نشانگر فیزیکی</h1>
          <p>
            نشانگر را روی کف و در مرکز محل قرارگیری محصول بگذارید. اندازهٔ
            چاپ نباید تغییر کند؛ مدل با واحد متر و مقیاس ثابت نمایش داده می‌شود.
          </p>
          <img
            className={styles.markerPreview}
            src={ARJS_HIRO_IMAGE_URL}
            alt="نشانگر Hiro برای واقعیت افزوده"
            width={280}
            height={280}
          />
          <ol className={styles.steps}>
            <li>نسخهٔ A4 نشانگر را با مقیاس ۱۰۰٪ چاپ کنید.</li>
            <li>برگه را کاملاً صاف روی زمین قرار دهید.</li>
            <li>دوربین را از فاصلهٔ حدود یک تا دو متر به نشانگر بگیرید.</li>
          </ol>
          <div className={styles.setupActions}>
            <button
              className={styles.primaryButton}
              type="button"
              onClick={() => setStarted(true)}
            >
              شروع دوربین
            </button>
            <Link
              className={styles.secondaryButton}
              href="/ar/marker"
              target="_blank"
            >
              دریافت نشانگر A4
            </Link>
            <Link className={styles.textLink} href={viewerUrl}>
              بازگشت به نمایش ۳۶۰ درجه
            </Link>
          </div>
          <p className={styles.privacyNote}>
            تصویر دوربین فقط روی همین دستگاه پردازش می‌شود و به سرور ارسال
            نمی‌شود.
          </p>
        </section>
      </main>
    );
  }

  return (
    <main className={styles.shell}>
      <div ref={stageRef} className={styles.stage} aria-hidden="true" />

      <header className={styles.topBar}>
        <div className={styles.statusBadge} data-tracking={tracking}>
          <span aria-hidden="true" />
          {tracking ? "نشانگر متصل است" : "در جست‌وجوی نشانگر"}
        </div>
        <Link className={styles.backButton} href={viewerUrl}>
          نمای ۳۶۰ درجه
        </Link>
      </header>

      <section className={styles.controlPanel} aria-live="polite">
        <p className={styles.statusText}>{status}</p>
        {scaleWarning ? (
          <p className={styles.warning} role="alert">
            {scaleWarning}
          </p>
        ) : null}
        {error ? (
          <div className={styles.runtimeError} role="alert">
            <p>{error}</p>
            <button
              type="button"
              onClick={() => {
                sessionRef.current?.dispose();
                sessionRef.current = null;
                setError(null);
                setRuntimeAttempt((attempt) => attempt + 1);
              }}
            >
              تلاش دوباره
            </button>
          </div>
        ) : null}
        <div className={styles.rotationControls}>
          <button
            type="button"
            disabled={!tracking}
            onClick={() => sessionRef.current?.rotateBy(Math.PI / 8)}
            aria-label="چرخاندن مدل به راست"
          >
            ↻ چرخش راست
          </button>
          <button
            type="button"
            disabled={!tracking}
            onClick={() => sessionRef.current?.rotateBy(-Math.PI / 8)}
            aria-label="چرخاندن مدل به چپ"
          >
            چرخش چپ ↺
          </button>
        </div>
        <div className={styles.dimensions} aria-label="ابعاد واقعی مدل">
          <span>عرض {formatCentimetres(manifest.dimensions.width_m)}</span>
          <span>ارتفاع {formatCentimetres(manifest.dimensions.height_m)}</span>
          <span>عمق {formatCentimetres(manifest.dimensions.depth_m)}</span>
        </div>
        <small>
          عرض قسمت سیاه نشانگر: {formatCentimetres(MARKER_SIZE_METRES)}
        </small>
      </section>
    </main>
  );
}
