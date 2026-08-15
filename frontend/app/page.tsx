"use client";

import dynamic from "next/dynamic";
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type DragEvent,
  type FormEvent
} from "react";
import { ARLauncher } from "@/components/ar/ARLauncher";
import { MaterialPicker } from "@/components/ui/MaterialPicker";
import { MultiViewUploader } from "@/components/ui/MultiViewUploader";
import { SavedModelLibrary } from "@/components/ui/SavedModelLibrary";
import { pipelineApiClient } from "@/lib/apiClient";
import type {
  OperatorDimensionsInput,
  ProductViewDirection
} from "@/lib/types";
import {
  ManifestValidationError,
  parseManifest
} from "@/lib/manifestParser";
import {
  readSharedManifest,
  resolveManifestForMobile
} from "@/lib/shareManifest";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

const ACCEPTED_FILE_EXTENSIONS = new Set([
  ".jpg",
  ".jpeg",
  ".jfif",
  ".png",
  ".webp",
  ".mp4",
  ".webm"
]);

const Viewer3D = dynamic(
  () =>
    import("@/components/canvas/Viewer3D").then((module) => module.Viewer3D),
  {
    ssr: false,
    loading: () => (
      <div className="viewer-bootstrap">در حال راه‌اندازی موتور سه‌بعدی…</div>
    )
  }
);

function describeError(error: unknown): string {
  if (error instanceof ManifestValidationError) {
    return `مانیفست معتبر نیست (${error.path}).`;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return "انجام درخواست ممکن نشد.";
}

function validateDroppedFile(file: File): void {
  const normalizedName = file.name.trim().toLowerCase();
  const extension = Array.from(ACCEPTED_FILE_EXTENSIONS).find((candidate) =>
    normalizedName.endsWith(candidate)
  );
  if (!extension) {
    throw new Error(
      "فرمت فایل پشتیبانی نمی‌شود. تصویر JPG، JPEG، PNG، WebP یا ویدئوی MP4 و WebM انتخاب کنید."
    );
  }
}

export default function ConfiguratorDashboard() {
  const manifest = useConfiguratorStore((state) => state.manifest);
  const setManifest = useConfiguratorStore((state) => state.setManifest);
  const setLoadingState = useConfiguratorStore(
    (state) => state.setLoadingState
  );
  const theme = useConfiguratorStore((state) => state.theme);
  const setTheme = useConfiguratorStore((state) => state.setTheme);
  const toggleTheme = useConfiguratorStore((state) => state.toggleTheme);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const themeInitializedRef = useRef(false);
  const [manifestInput, setManifestInput] = useState("");
  const [manifestUrl, setManifestUrl] = useState("");
  const [showImport, setShowImport] = useState(false);
  const [showLibrary, setShowLibrary] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [autoRotate, setAutoRotate] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [operatorLength, setOperatorLength] = useState("");
  const [operatorWidth, setOperatorWidth] = useState("");
  const [operatorHeight, setOperatorHeight] = useState("");

  const resolveOperatorDimensions =
    useCallback((): OperatorDimensionsInput | undefined => {
      const rawValues = [
        operatorLength.trim(),
        operatorWidth.trim(),
        operatorHeight.trim()
      ];
      if (rawValues.some((value) => value.length === 0)) {
        throw new Error(
          "برای مقیاس دقیق، طول، عرض و ارتفاع را کامل وارد کنید."
        );
      }
      const values = rawValues.map(Number);
      if (
        values.some(
          (value) =>
            !Number.isFinite(value) || value < 0.1 || value > 10_000
        )
      ) {
        throw new Error(
          "ابعاد باید عددی مثبت و بر حسب سانتی‌متر باشند."
        );
      }
      return {
        length: values[0]!,
        width: values[1]!,
        height: values[2]!,
        unit: "cm"
      };
    }, [operatorHeight, operatorLength, operatorWidth]);

  const commitManifest = useCallback(
    (raw: unknown) => {
      const parsed = parseManifest(raw);
      const publicManifest =
        typeof window === "undefined"
          ? parsed
          : resolveManifestForMobile(
              parsed,
              window.location.href,
              process.env.NEXT_PUBLIC_ASSET_URL
            );
      if (!publicManifest.qa_passed) {
        throw new ManifestValidationError(
          "manifest.qa_passed",
          "only QA-approved assets can enter the renderer"
        );
      }
      setManifest(publicManifest);
      setError(null);
      setLoadingState(false, "آماده", 100);
      setShowImport(false);
    },
    [setLoadingState, setManifest]
  );

  useEffect(() => {
    try {
      const sharedManifest = readSharedManifest(window.location.href);
      if (sharedManifest) {
        commitManifest(sharedManifest);
        setNotice("پیکربندی اشتراکی موبایل بازیابی شد.");
      }
    } catch (caught) {
      setError(describeError(caught));
    }
  }, [commitManifest]);

  useEffect(() => {
    if (!themeInitializedRef.current) {
      themeInitializedRef.current = true;
      const storedTheme = window.localStorage.getItem("arcore-theme");
      const preferredTheme = window.matchMedia("(prefers-color-scheme: dark)")
        .matches
        ? "dark"
        : "light";
      const resolvedTheme =
        storedTheme === "dark" || storedTheme === "light"
          ? storedTheme
          : preferredTheme;
      if (resolvedTheme !== theme) {
        setTheme(resolvedTheme);
        return;
      }
    }
    document.documentElement.dataset.theme = theme;
    document.documentElement.style.colorScheme = theme;
    window.localStorage.setItem("arcore-theme", theme);
  }, [setTheme, theme]);

  const processMedia = useCallback(
    async (
      files: readonly File[],
      viewOrder?: readonly ProductViewDirection[]
    ) => {
      for (const file of files) {
        validateDroppedFile(file);
      }
      const imageFiles = files.filter(
        (file) => !file.name.toLowerCase().match(/\.(mp4|webm)$/)
      );
      if (imageFiles.length > 1 && !viewOrder) {
        throw new Error(
          "برای ساخت دقیق چندنما، چهار تصویر را در کادرهای جلو، چپ، پشت و راست قرار دهید."
        );
      }
      setError(null);
      setNotice(null);
      const dimensions = resolveOperatorDimensions();
      const options = {
        materialCategory: "fabric",
        ...(dimensions ? { dimensions } : {}),
        ...(viewOrder ? { viewOrder } : {}),
        onProgress: (progress: {
          phase: string;
          message: string;
          percent: number;
        }) => {
          setLoadingState(
            progress.phase !== "complete",
            progress.message,
            progress.percent
          );
        }
      };
      const result =
        files.length === 1 &&
        !files[0]!.name.toLowerCase().match(/\.(mp4|webm)$/)
          ? await pipelineApiClient.processImage(files[0]!, options)
          : await pipelineApiClient.processFiles(files, options);
      commitManifest(result.manifest);
      setNotice(
        result.warning ??
          `${files.length > 1 ? "نماهای محصول" : "فایل محصول"} با موفقیت پردازش شد و مدل از کنترل کیفیت عبور کرد.`
      );
    },
    [commitManifest, resolveOperatorDimensions, setLoadingState]
  );

  const processSelectedFiles = useCallback(
    async (
      files: readonly File[],
      viewOrder?: readonly ProductViewDirection[]
    ) => {
      try {
        await processMedia(files, viewOrder);
      } catch (caught) {
        setLoadingState(false, "پردازش متوقف شد", 0);
        setError(describeError(caught));
      }
    },
    [processMedia, setLoadingState]
  );

  const handleFile = (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (files.length > 0) {
      void processSelectedFiles(files);
    }
  };

  const handleDragOver = (event: DragEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "copy";
    setIsDragging(true);
  };

  const handleDragLeave = (event: DragEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
  };

  const handleDrop = (event: DragEvent<HTMLButtonElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setIsDragging(false);
    const files = Array.from(event.dataTransfer.files ?? []);
    if (files.length > 0) {
      void processSelectedFiles(files);
    }
  };

  const handleManifestText = (event: FormEvent) => {
    event.preventDefault();
    try {
      commitManifest(JSON.parse(manifestInput) as unknown);
    } catch (caught) {
      setError(
        caught instanceof SyntaxError
          ? "ساختار JSON مانیفست معتبر نیست."
          : describeError(caught)
      );
    }
  };

  const handleManifestUrl = async () => {
    try {
      const parsedUrl = new URL(manifestUrl);
      if (!["http:", "https:"].includes(parsedUrl.protocol)) {
        throw new Error("نشانی مانیفست باید با HTTP یا HTTPS آغاز شود.");
      }
      setError(null);
      setLoadingState(true, "در حال دریافت مانیفست", 28);
      const response = await fetch(parsedUrl.toString(), {
        headers: { Accept: "application/json" }
      });
      if (!response.ok) {
        throw new Error(
          `دریافت مانیفست با خطای HTTP ${response.status} روبه‌رو شد.`
        );
      }
      commitManifest((await response.json()) as unknown);
    } catch (caught) {
      setLoadingState(false, "ورود مانیفست متوقف شد", 0);
      setError(describeError(caught));
    }
  };

  return (
    <main className="app-shell">
      <header className="topbar">
        <a className="brand" href="#" aria-label="صفحه اصلی آتلیه واقعیت افزوده">
          <span className="brand-mark">
            <i />
            <i />
          </span>
          <span>
            آتلیه <em>AR</em>
          </span>
        </a>
        <div className="topbar-actions">
          {manifest ? (
            <div className="model-badge">
              <i />
              <span>
                <small>مدل</small>
                <bdi>{manifest.model_id}</bdi>
              </span>
              <b dir="ltr">{manifest.payload_size_mb.toFixed(2)} MB</b>
            </div>
          ) : null}
          <button
            type="button"
            className={`icon-button${autoRotate ? " is-active" : ""}`}
            aria-pressed={autoRotate}
            onClick={() => setAutoRotate((value) => !value)}
            title="چرخش خودکار"
          >
            ↻
          </button>
          <button
            type="button"
            className="icon-button"
            aria-label={
              theme === "light"
                ? "فعال‌کردن پوسته تیره"
                : "فعال‌کردن پوسته روشن"
            }
            title={theme === "light" ? "پوسته تیره" : "پوسته روشن"}
            onClick={toggleTheme}
          >
            {theme === "light" ? "☾" : "☀"}
          </button>
          <button
            type="button"
            className="quiet-button model-library-trigger"
            onClick={() => setShowLibrary(true)}
          >
            مدل‌های ذخیره‌شده
          </button>
          <button
            type="button"
            className="quiet-button"
            onClick={() => setShowImport((value) => !value)}
          >
            ورود مانیفست
          </button>
          <button
            type="button"
            className="primary-button"
            onClick={() => fileInputRef.current?.click()}
          >
            <span>＋</span>
            ساخت مدل
          </button>
          <input
            ref={fileInputRef}
            className="sr-only"
            type="file"
            accept=".jpg,.jpeg,.jfif,.png,.webp,.mp4,.webm,image/jpeg,image/png,image/webp,image/jfif,video/mp4,video/webm"
            multiple
            onChange={handleFile}
            aria-label="انتخاب تصویرها یا ویدئوی محصول"
            suppressHydrationWarning
          />
        </div>
      </header>

      <section className="workspace">
        <div className="viewer-column">
          <div className="scene-label">
            <span>۰۱</span>
            <div>
              <p>استودیوی تعاملی</p>
              <small>
                {manifest ? "مدل نهایی" : "پیش‌نمایش آزمایشی"}
              </small>
            </div>
          </div>
          <Viewer3D manifest={manifest} autoRotate={autoRotate} />
        </div>

        <div className="control-column">
          <nav className="workflow-steps" aria-label="مراحل ساخت تجربه واقعیت افزوده">
            <div className={!manifest ? "is-active" : "is-complete"}>
              <span>۱</span>
              <p>
                <b>بارگذاری</b>
                <small>تصویر یا ویدئو</small>
              </p>
            </div>
            <div className={manifest ? "is-active" : ""}>
              <span>۲</span>
              <p>
                <b>پیکربندی</b>
                <small>رنگ و متریال</small>
              </p>
            </div>
            <div className={manifest ? "is-ready" : ""}>
              <span>۳</span>
              <p>
                <b>نمایش در فضا</b>
                <small>موبایل و WebAR</small>
              </p>
            </div>
          </nav>

          <div className="intro-copy">
            <p className="eyebrow">طراحی‌شده برای فضای شما</p>
            <h1>
              مبلمان را
              <br />
              <em>همان‌طور که می‌خواهید بسازید.</em>
            </h1>
            <p>
              رنگ و جنس هر بخش را زنده تغییر دهید؛ با متریال‌های دقیق PBR و
              بدون نیاز به نصب برنامه.
            </p>
          </div>

          {error ? (
            <div className="inline-error" role="alert">
              <span>!</span>
              <p>{error}</p>
              <button type="button" onClick={() => setError(null)}>
                بستن
              </button>
            </div>
          ) : null}

          {notice ? (
            <div className="inline-notice" role="status">
              <span>✓</span>
              <p>{notice}</p>
              <button type="button" onClick={() => setNotice(null)}>
                بستن
              </button>
            </div>
          ) : null}

          {manifest?.dimensions ? (
            <section className="dimensions-card" aria-label="ابعاد واقعی مدل">
              <div>
                <span>عرض</span>
                <strong dir="ltr">
                  {manifest.dimensions.width_m.toFixed(2)} m
                </strong>
              </div>
              <div>
                <span>ارتفاع</span>
                <strong dir="ltr">
                  {manifest.dimensions.height_m.toFixed(2)} m
                </strong>
              </div>
              <div>
                <span>عمق</span>
                <strong dir="ltr">
                  {manifest.dimensions.depth_m.toFixed(2)} m
                </strong>
              </div>
            </section>
          ) : null}

          {manifest?.geometry_provenance ? (
            manifest.geometry_provenance.fallback_used ? (
              <div className="provenance-status is-fallback" role="status">
                <span>!</span>
                <p>
                  سرویس تولید هندسه در دسترس نبود؛ مدل استاندارد مبلمان آفلاین
                  جایگزین شد.
                  {manifest.geometry_provenance.provider_errors.length > 0
                    ? ` (${manifest.geometry_provenance.provider_errors.length.toLocaleString("fa-IR")} خطای سرویس ثبت شد)`
                    : ""}
                </p>
              </div>
            ) : (
              <div className="provenance-status" role="status">
                <span>✓</span>
                <p>
                  هندسه اختصاصی توسط{" "}
                  <bdi>{manifest.geometry_provenance.provider}</bdi> ساخته شد.
                </p>
              </div>
            )
          ) : null}

          {manifest?.qa_status === "scale_warning" ? (
            <div className="inline-error" role="status">
              <span>!</span>
              <p>
                اختلاف ابعاد مدل نهایی از تلرانس ۵٪ بیشتر است؛ پیش از انتشار
                محصول، اندازه‌ها را بررسی و دوباره کالیبره کنید.
              </p>
            </div>
          ) : null}

          {showImport ? (
            <form className="import-panel" onSubmit={handleManifestText}>
              <div className="import-heading">
                <div>
                  <p className="eyebrow">درگاه مانیفست</p>
                  <h2>اتصال یک مدل</h2>
                </div>
                <button
                  type="button"
                  aria-label="بستن پنجره ورود مانیفست"
                  onClick={() => setShowImport(false)}
                >
                  ×
                </button>
              </div>
              <label htmlFor="manifest-url">نشانی مانیفست</label>
              <div className="url-row">
                <input
                  id="manifest-url"
                  type="url"
                  value={manifestUrl}
                  onChange={(event) => setManifestUrl(event.target.value)}
                  placeholder="https://cdn.example.com/model/manifest.json"
                  dir="ltr"
                  suppressHydrationWarning
                />
                <button
                  type="button"
                  onClick={handleManifestUrl}
                  disabled={!manifestUrl}
                >
                  دریافت
                </button>
              </div>
              <span className="divider-label">یا JSON را وارد کنید</span>
              <textarea
                aria-label="مانیفست JSON پیکربندی"
                value={manifestInput}
                onChange={(event) => setManifestInput(event.target.value)}
                placeholder={'{"model_id":"sofa-01", ...}'}
                spellCheck={false}
                dir="ltr"
                suppressHydrationWarning
              />
              <button
                className="primary-button import-submit"
                type="submit"
                disabled={!manifestInput.trim()}
              >
                اعتبارسنجی و نمایش
              </button>
            </form>
          ) : (
            <>
              <MaterialPicker />
              {manifest ? <ARLauncher manifest={manifest} /> : null}
            </>
          )}

          {!manifest && !showImport ? (
            <MultiViewUploader
              onSubmit={(files, viewOrder) =>
                void processSelectedFiles(files, viewOrder)
              }
            />
          ) : null}

          {!manifest && !showImport ? (
            <section
              className="operator-dimensions"
              aria-labelledby="operator-dimensions-title"
            >
              <div>
                <p className="eyebrow">کالیبراسیون مقیاس ۱:۱</p>
                <h2 id="operator-dimensions-title">ابعاد واقعی محصول</h2>
                <small>
                  اختیاری: Tripo اندازه را خودکار برآورد می‌کند؛ برای مقیاس ممیزی‌شده ۱:۱ هر سه مقدار را وارد کنید.
                </small>
              </div>
              <div className="operator-dimensions-grid">
                <label>
                  <span>طول</span>
                  <input
                    aria-label="طول"
                    type="number"
                    min="0.1"
                    max="10000"
                    step="0.1"
                    inputMode="decimal"
                    value={operatorLength}
                    required
                    onChange={(event) =>
                      setOperatorLength(event.target.value)
                    }
                    placeholder="220"
                    dir="ltr"
                    suppressHydrationWarning
                  />
                  <small>cm</small>
                </label>
                <label>
                  <span>عرض</span>
                  <input
                    aria-label="عرض"
                    type="number"
                    min="0.1"
                    max="10000"
                    step="0.1"
                    inputMode="decimal"
                    value={operatorWidth}
                    required
                    onChange={(event) =>
                      setOperatorWidth(event.target.value)
                    }
                    placeholder="128"
                    dir="ltr"
                    suppressHydrationWarning
                  />
                  <small>cm</small>
                </label>
                <label>
                  <span>ارتفاع</span>
                  <input
                    aria-label="ارتفاع"
                    type="number"
                    min="0.1"
                    max="10000"
                    step="0.1"
                    inputMode="decimal"
                    value={operatorHeight}
                    required
                    onChange={(event) =>
                      setOperatorHeight(event.target.value)
                    }
                    placeholder="94"
                    dir="ltr"
                    suppressHydrationWarning
                  />
                  <small>cm</small>
                </label>
              </div>
            </section>
          ) : null}

          {!manifest && !showImport ? (
            <button
              type="button"
              className={`drop-prompt${isDragging ? " is-dragging" : ""}`}
              onClick={() => fileInputRef.current?.click()}
              onDragOver={handleDragOver}
              onDragLeave={handleDragLeave}
              onDrop={handleDrop}
              aria-label="بارگذاری تصویرها یا ویدئوی محصول با انتخاب یا کشیدن فایل"
            >
              <span>↑</span>
              <div>
                <strong>
                  {isDragging
                    ? "برای بارگذاری، فایل را رها کنید"
                    : "تصویرها یا ویدئوی محصول را بارگذاری کنید"}
                </strong>
                <small>برای عکس‌ها از چهار کادر استاندارد بالا استفاده کنید؛ این بخش برای ویدئوی MP4 / WebM است</small>
              </div>
              <i>{isDragging ? "رها کنید" : "ساخت مدل"}</i>
            </button>
          ) : null}
        </div>
      </section>

      <footer>
        <span>WebGL / PBR</span>
        <p>هندسه و متریال، مستقل و هماهنگ با یکدیگر.</p>
        <span>سقف تحویل ۵ مگابایت</span>
      </footer>
      {showLibrary ? (
        <SavedModelLibrary
          onClose={() => setShowLibrary(false)}
          onSelect={(storedManifest) => {
            commitManifest(storedManifest);
            setShowLibrary(false);
            setNotice("مدل ذخیره‌شده بدون تولید دوباره از S3 بازیابی شد.");
          }}
        />
      ) : null}
    </main>
  );
}
