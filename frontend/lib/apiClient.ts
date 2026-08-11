import { parseManifest } from "@/lib/manifestParser";
import type {
  BakedAssetResponse,
  ConfiguratorManifest,
  MaterialBakeOverrides,
  OperatorDimensionsInput,
  PipelineJobAccepted,
  PipelineJobResult,
  PipelineProcessResult,
  ProductCatalogResponse,
  ProductViewDirection,
  StoredProduct,
  UploadProgress
} from "@/lib/types";

const DEVELOPMENT_PIPELINE_URL =
  "http://127.0.0.1:8000/api/v1/pipeline/process";
const PRODUCTION_PIPELINE_URL = "/api/pipeline";
const DEVELOPMENT_PIPELINE_JOBS_URL =
  "http://127.0.0.1:8000/api/v1/pipeline/jobs";
const PRODUCTION_PIPELINE_JOBS_URL = "/api/pipeline/jobs";
const DEVELOPMENT_AR_EXPORT_URL =
  "http://127.0.0.1:8000/api/v1/ar/export-usdz";
const PRODUCTION_AR_EXPORT_URL = "/api/ar/export-usdz";
const DEVELOPMENT_BAKE_URL =
  "http://127.0.0.1:8000/api/v1/ar/bake-configured-asset";
const PRODUCTION_BAKE_URL = "/api/ar/bake-configured-asset";
const DEFAULT_FALLBACK_MANIFEST_URL = "/mocks/fallback_manifest.json";
// Tripo/Meshy jobs can legitimately take several minutes on a CPU-only VPS.
// The upload itself returns 202 immediately; this deadline only bounds the
// client-side polling window and is configurable for staging/OAT.
const DEFAULT_TIMEOUT_MS = 900_000;
const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
const MAX_VIDEO_BYTES = 60 * 1024 * 1024;
const MAX_IMAGE_COUNT = 8;
const MAX_TOTAL_UPLOAD_BYTES = 60 * 1024 * 1024;
const MAX_GLB_BYTES = 100 * 1024 * 1024;
const MAX_USDZ_BYTES = 5 * 1024 * 1024;
const ACCEPTED_IMAGE_TYPES = new Set([
  "image/jpeg",
  "image/jfif",
  "image/png",
  "image/webp"
]);
const ACCEPTED_VIDEO_TYPES = new Set(["video/mp4", "video/webm"]);

function localFallbackEnabled(): boolean {
  // Local preview fallback is useful for development, but returning a
  // different furniture item from a production upload is unsafe for OAT.
  return process.env.NEXT_PUBLIC_ENABLE_LOCAL_FALLBACK?.trim().toLowerCase() !== "false";
}

function configuredPipelineTimeoutMs(): number {
  const raw = process.env.NEXT_PUBLIC_PIPELINE_TIMEOUT_MS?.trim();
  if (!raw) {
    return DEFAULT_TIMEOUT_MS;
  }
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed >= 30_000
    ? Math.min(parsed, 1_800_000)
    : DEFAULT_TIMEOUT_MS;
}

export interface PipelineApiClientOptions {
  endpoint?: string;
  jobEndpoint?: string;
  arExportEndpoint?: string;
  bakeEndpoint?: string;
  catalogEndpoint?: string;
  fallbackManifestUrl?: string;
  timeoutMs?: number;
  pollIntervalMs?: number;
  xhrFactory?: () => XMLHttpRequest;
  fallbackLoader?: () => Promise<unknown>;
  fetcher?: typeof fetch;
}

export interface ProcessImageOptions {
  materialCategory?: string;
  dimensions?: OperatorDimensionsInput;
  viewOrder?: readonly ProductViewDirection[];
  onProgress?: (progress: UploadProgress) => void;
}

export type ProcessMediaOptions = ProcessImageOptions;

class PipelineRequestError extends Error {
  readonly status?: number;

  constructor(message: string, status?: number) {
    super(message);
    this.name = "PipelineRequestError";
    this.status = status;
  }
}

function defaultEndpoint(): string {
  const configured = process.env.NEXT_PUBLIC_PIPELINE_API_URL?.trim();
  if (configured) {
    return configured;
  }
  const apiOrigin = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (apiOrigin) {
    return `${apiOrigin.replace(/\/+$/, "")}/api/v1/pipeline/process`;
  }
  return process.env.NODE_ENV === "development"
    ? DEVELOPMENT_PIPELINE_URL
    : PRODUCTION_PIPELINE_URL;
}

function defaultARExportEndpoint(): string {
  const configured = process.env.NEXT_PUBLIC_AR_EXPORT_API_URL?.trim();
  if (configured) {
    return configured;
  }
  const apiOrigin = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (apiOrigin) {
    return `${apiOrigin.replace(/\/+$/, "")}/api/v1/ar/export-usdz`;
  }
  return process.env.NODE_ENV === "development"
    ? DEVELOPMENT_AR_EXPORT_URL
    : PRODUCTION_AR_EXPORT_URL;
}

function defaultJobEndpoint(): string {
  const configured = process.env.NEXT_PUBLIC_PIPELINE_JOBS_API_URL?.trim();
  if (configured) {
    return configured;
  }
  return process.env.NODE_ENV === "development"
    ? DEVELOPMENT_PIPELINE_JOBS_URL
    : PRODUCTION_PIPELINE_JOBS_URL;
}

function deriveJobEndpoint(endpoint: string): string {
  const configured = process.env.NEXT_PUBLIC_PIPELINE_JOBS_API_URL?.trim();
  if (configured) {
    return configured;
  }
  if (endpoint.endsWith("/process")) {
    return `${endpoint.slice(0, -"/process".length)}/jobs`;
  }
  if (endpoint.endsWith("/api/pipeline")) {
    return `${endpoint}/jobs`;
  }
  return defaultJobEndpoint();
}

function defaultBakeEndpoint(): string {
  const configured = process.env.NEXT_PUBLIC_AR_BAKE_API_URL?.trim();
  if (configured) {
    return configured;
  }
  const apiOrigin = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (apiOrigin) {
    return `${apiOrigin.replace(/\/+$/, "")}/api/v1/ar/bake-configured-asset`;
  }
  return process.env.NODE_ENV === "development"
    ? DEVELOPMENT_BAKE_URL
    : PRODUCTION_BAKE_URL;
}

function hasExtension(file: File, extensions: readonly string[]): boolean {
  const name = file.name.trim().toLowerCase();
  return extensions.some((extension) => name.endsWith(extension));
}

function isVideoFile(file: File): boolean {
  return (
    ACCEPTED_VIDEO_TYPES.has(file.type.toLowerCase()) ||
    hasExtension(file, [".mp4", ".webm"])
  );
}

function validateImage(file: File): void {
  const extensionIsJfif = file.name.toLowerCase().endsWith(".jfif");
  const acceptedImageExtension = hasExtension(file, [
    ".jpg",
    ".jpeg",
    ".jfif",
    ".png",
    ".webp"
  ]);
  if (
    !ACCEPTED_IMAGE_TYPES.has(file.type.toLowerCase()) &&
    !extensionIsJfif &&
    !acceptedImageExtension
  ) {
    throw new PipelineRequestError(
      "یک تصویر محصول با فرمت JPEG، JFIF، PNG یا WebP انتخاب کنید."
    );
  }
  if (file.size === 0 || file.size > MAX_IMAGE_BYTES) {
    throw new PipelineRequestError(
      "حجم تصویر باید بیشتر از صفر و حداکثر ۱۲ مگابایت باشد."
    );
  }
}

function validateMediaFiles(files: readonly File[]): void {
  if (files.length === 0) {
    throw new PipelineRequestError("حداقل یک تصویر یا ویدئو انتخاب کنید.");
  }

  let imageCount = 0;
  let videoCount = 0;
  let totalBytes = 0;
  for (const file of files) {
    totalBytes += file.size;
    if (isVideoFile(file)) {
      videoCount += 1;
      if (file.size === 0 || file.size > MAX_VIDEO_BYTES) {
        throw new PipelineRequestError(
          "حجم ویدئو باید بیشتر از صفر و حداکثر ۶۰ مگابایت باشد."
        );
      }
    } else {
      imageCount += 1;
      validateImage(file);
    }
  }

  if (imageCount > MAX_IMAGE_COUNT) {
    throw new PipelineRequestError(
      `حداکثر ${MAX_IMAGE_COUNT} تصویر برای بازسازی چندنما قابل بارگذاری است.`
    );
  }
  if (videoCount > 1) {
    throw new PipelineRequestError("در هر پردازش فقط یک ویدئو انتخاب کنید.");
  }
  if (totalBytes > MAX_TOTAL_UPLOAD_BYTES) {
    throw new PipelineRequestError(
      "حجم مجموع فایل‌ها نباید بیشتر از ۶۰ مگابایت باشد."
    );
  }
}

function normalizeUploadFile(file: File): File {
  if (
    file.type === "image/jfif" ||
    (!file.type && file.name.toLowerCase().endsWith(".jfif"))
  ) {
    return new File([file], file.name, {
      type: "image/jpeg",
      lastModified: file.lastModified
    });
  }
  return file;
}

function emitProgress(
  callback: ProcessImageOptions["onProgress"],
  progress: UploadProgress
): void {
  callback?.({
    ...progress,
    percent: Math.min(100, Math.max(0, Math.round(progress.percent)))
  });
}

function validateOperatorDimensions(
  dimensions: OperatorDimensionsInput | undefined
): void {
  if (!dimensions) {
    return;
  }
  if (dimensions.unit !== "cm") {
    throw new PipelineRequestError(
      "واحد ابعاد فیزیکی باید سانتی‌متر باشد."
    );
  }
  for (const [name, value] of Object.entries(dimensions)) {
    if (name === "unit") {
      continue;
    }
    if (
      typeof value !== "number" ||
      !Number.isFinite(value) ||
      value < 0.1 ||
      value > 10_000
    ) {
      throw new PipelineRequestError(
        "طول، عرض و ارتفاع باید عددی مثبت و معتبر باشند."
      );
    }
  }
}

function isPipelineJobAccepted(value: unknown): value is PipelineJobAccepted {
  if (!value || typeof value !== "object") {
    return false;
  }
  const record = value as Record<string, unknown>;
  return (
    typeof record.job_id === "string" &&
    /^job_[a-f0-9]{32}$/.test(record.job_id) &&
    record.status === "processing"
  );
}

function isPipelineJobResult(value: unknown): value is PipelineJobResult {
  if (!value || typeof value !== "object") {
    return false;
  }
  const record = value as Record<string, unknown>;
  return (
    typeof record.job_id === "string" &&
    ["processing", "completed", "failed"].includes(String(record.status))
  );
}

export class PipelineApiClient {
  private readonly endpoint: string;
  private readonly jobEndpoint: string;
  private readonly arExportEndpoint: string;
  private readonly bakeEndpoint: string;
  private readonly catalogEndpoint: string;
  private readonly fallbackManifestUrl: string;
  private readonly timeoutMs: number;
  private readonly pollIntervalMs: number;
  private readonly xhrFactory: () => XMLHttpRequest;
  private readonly fallbackLoader: () => Promise<unknown>;
  private readonly fetcher: typeof fetch;

  constructor(options: PipelineApiClientOptions = {}) {
    this.endpoint = options.endpoint ?? defaultEndpoint();
    this.jobEndpoint = options.jobEndpoint ?? deriveJobEndpoint(this.endpoint);
    this.arExportEndpoint =
      options.arExportEndpoint ?? defaultARExportEndpoint();
    this.bakeEndpoint = options.bakeEndpoint ?? defaultBakeEndpoint();
    this.catalogEndpoint = options.catalogEndpoint ?? "/api/models";
    this.fallbackManifestUrl =
      options.fallbackManifestUrl ?? DEFAULT_FALLBACK_MANIFEST_URL;
    this.timeoutMs = options.timeoutMs ?? configuredPipelineTimeoutMs();
    this.pollIntervalMs = Math.max(100, options.pollIntervalMs ?? 1000);
    this.xhrFactory =
      options.xhrFactory ??
      (() => {
        if (typeof XMLHttpRequest === "undefined") {
          throw new PipelineRequestError(
            "ارسال فایل در این محیط در دسترس نیست."
          );
        }
        return new XMLHttpRequest();
      });
    this.fetcher =
      options.fetcher ??
      ((input, init) => globalThis.fetch(input, init));
    this.fallbackLoader =
      options.fallbackLoader ??
      (async () => {
        const response = await this.fetcher(this.fallbackManifestUrl, {
          headers: { Accept: "application/json" },
          cache: "no-store"
        });
        if (!response.ok) {
          throw new PipelineRequestError(
            `دریافت مانیفست جایگزین با خطای HTTP ${response.status} روبه‌رو شد.`,
            response.status
          );
        }
        return response.json() as Promise<unknown>;
      });
  }

  async createUsdzObjectUrl(
    geometryUrl: string,
    signal?: AbortSignal
  ): Promise<string> {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), this.timeoutMs);
    const abort = () => controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    try {
      const geometryResponse = await this.fetcher(geometryUrl, {
        headers: { Accept: "model/gltf-binary,application/octet-stream" },
        cache: "force-cache",
        signal: controller.signal
      });
      if (!geometryResponse.ok) {
        throw new PipelineRequestError(
          `دریافت هندسه با خطای HTTP ${geometryResponse.status} روبه‌رو شد.`,
          geometryResponse.status
        );
      }
      const declaredSize = Number(
        geometryResponse.headers.get("content-length") ?? "0"
      );
      if (declaredSize > MAX_GLB_BYTES) {
        throw new PipelineRequestError(
          "حجم هندسه از سقف مجاز واقعیت افزوده بیشتر است."
        );
      }
      const glbBytes = await geometryResponse.arrayBuffer();
      const glbMagic = new Uint8Array(glbBytes, 0, Math.min(4, glbBytes.byteLength));
      if (
        glbBytes.byteLength < 12 ||
        glbBytes.byteLength > MAX_GLB_BYTES ||
        String.fromCharCode(...glbMagic) !== "glTF"
      ) {
        throw new PipelineRequestError("فایل هندسه یک GLB معتبر نیست.");
      }

      const formData = new FormData();
      formData.append(
        "mesh",
        new Blob([glbBytes], { type: "model/gltf-binary" }),
        "configurator.glb"
      );
      const exportResponse = await this.fetcher(this.arExportEndpoint, {
        method: "POST",
        body: formData,
        headers: { Accept: "model/vnd.usdz+zip" },
        cache: "no-store",
        signal: controller.signal
      });
      if (!exportResponse.ok) {
        throw new PipelineRequestError(
          `خروجی USDZ با خطای HTTP ${exportResponse.status} روبه‌رو شد.`,
          exportResponse.status
        );
      }
      const usdzBytes = await exportResponse.arrayBuffer();
      const usdzMagic = new Uint8Array(
        usdzBytes,
        0,
        Math.min(2, usdzBytes.byteLength)
      );
      if (
        usdzBytes.byteLength < 4 ||
        usdzBytes.byteLength > MAX_USDZ_BYTES ||
        String.fromCharCode(...usdzMagic) !== "PK"
      ) {
        throw new PipelineRequestError(
          "سرویس خروجی USDZ یک بسته نامعتبر برگرداند."
        );
      }
      return URL.createObjectURL(
        new Blob([usdzBytes], { type: "model/vnd.usdz+zip" })
      );
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  }

  async processImage(
    file: File,
    options: ProcessImageOptions = {}
  ): Promise<PipelineProcessResult> {
    return this.processFiles([file], options);
  }

  async listStoredModels(limit = 24): Promise<StoredProduct[]> {
    const boundedLimit = Math.min(100, Math.max(1, Math.trunc(limit)));
    const endpoint = new URL(
      this.catalogEndpoint,
      typeof window === "undefined" ? "http://localhost" : window.location.origin
    );
    endpoint.searchParams.set("limit", String(boundedLimit));
    const requestUrl = this.catalogEndpoint.startsWith("http")
      ? endpoint.toString()
      : `${endpoint.pathname}${endpoint.search}`;
    const response = await this.fetcher(requestUrl, {
      headers: { Accept: "application/json" },
      cache: "no-store"
    });
    if (!response.ok) {
      throw new PipelineRequestError(
        `دریافت کتابخانه مدل‌ها با خطای HTTP ${response.status} روبه‌رو شد.`,
        response.status
      );
    }
    const payload = (await response.json()) as Partial<ProductCatalogResponse>;
    if (!Array.isArray(payload.items)) {
      throw new PipelineRequestError("پاسخ کتابخانه مدل‌ها معتبر نیست.");
    }
    return payload.items.map((item) => ({
      ...item,
      manifest: parseManifest(item.manifest)
    }));
  }

  async processFiles(
    files: readonly File[],
    options: ProcessMediaOptions = {}
  ): Promise<PipelineProcessResult> {
    validateMediaFiles(files);
    validateOperatorDimensions(options.dimensions);
    try {
      const rawResponse = await this.uploadToBackend(files, options);
      const rawManifest = isPipelineJobAccepted(rawResponse)
        ? await this.pollPipelineJob(rawResponse.job_id, options)
        : rawResponse;
      emitProgress(options.onProgress, {
        phase: "validating",
        percent: 94,
        message: "در حال اعتبارسنجی مانیفست"
      });
      const manifest = parseManifest(rawManifest);
      if (!manifest.qa_passed) {
        throw new PipelineRequestError(
          "مدل دریافتی از کنترل کیفیت عبور نکرد."
        );
      }
      emitProgress(options.onProgress, {
        phase: "complete",
        percent: 100,
        message: "آماده"
      });
      return { manifest, source: "backend" };
    } catch (error) {
      if (!localFallbackEnabled()) {
        throw error;
      }
      emitProgress(options.onProgress, {
        phase: "fallback",
        percent: 88,
        message: "در حال بارگذاری پیش‌نمایش محلی"
      });
      const manifest = parseManifest(await this.fallbackLoader());
      emitProgress(options.onProgress, {
        phase: "complete",
        percent: 100,
        message: "پیش‌نمایش آفلاین آماده است"
      });
      return {
        manifest,
        source: "fallback",
        warning:
          "سرویس پردازش در دسترس نبود؛ پیش‌نمایش محلی سازگار با واقعیت افزوده بارگذاری شد."
      };
    }
  }

  async bakeConfiguredAsset(
    modelId: string,
    zones: MaterialBakeOverrides,
    signal?: AbortSignal
  ): Promise<BakedAssetResponse> {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), this.timeoutMs);
    const abort = () => controller.abort();
    signal?.addEventListener("abort", abort, { once: true });
    try {
      const response = await this.fetcher(this.bakeEndpoint, {
        method: "POST",
        headers: {
          Accept: "application/json",
          "Content-Type": "application/json"
        },
        body: JSON.stringify({ model_id: modelId, zones }),
        cache: "no-store",
        signal: controller.signal
      });
      if (!response.ok) {
        throw new PipelineRequestError(
          `ساخت نسخهٔ مواد با خطای HTTP ${response.status} روبه‌رو شد.`,
          response.status
        );
      }
      const payload = (await response.json()) as Partial<BakedAssetResponse>;
      if (
        typeof payload.model_id !== "string" ||
        typeof payload.geometry_url !== "string" ||
        !payload.manifest
      ) {
        throw new PipelineRequestError("پاسخ ساخت دارایی ساختار نامعتبری دارد.");
      }
      return payload as BakedAssetResponse;
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", abort);
    }
  }

  private async pollPipelineJob(
    jobId: string,
    options: ProcessMediaOptions
  ): Promise<ConfiguratorManifest> {
    const startedAt = Date.now();
    const endpoint = `${this.jobEndpoint.replace(/\/+$/, "")}/${encodeURIComponent(jobId)}`;
    while (Date.now() - startedAt < this.timeoutMs) {
      const response = await this.fetcher(endpoint, {
        headers: { Accept: "application/json" },
        cache: "no-store"
      });
      if (!response.ok) {
        throw new PipelineRequestError(
          `استعلام Job با خطای HTTP ${response.status} روبه‌رو شد.`,
          response.status
        );
      }
      const payload = (await response.json()) as unknown;
      if (!isPipelineJobResult(payload)) {
        throw new PipelineRequestError("پاسخ Job ساختار نامعتبری دارد.");
      }
      emitProgress(options.onProgress, {
        phase: payload.status === "completed" ? "validating" : "processing",
        percent: payload.progress?.percent ?? 80,
        message: payload.progress?.message ?? "در حال پردازش مدل"
      });
      if (payload.status === "completed" && payload.manifest) {
        return payload.manifest;
      }
      if (payload.status === "failed") {
        throw new PipelineRequestError(payload.error ?? "پردازش Job ناموفق بود.");
      }
      await new Promise<void>((resolve) =>
        setTimeout(resolve, this.pollIntervalMs)
      );
    }
    throw new PipelineRequestError("زمان انتظار برای تکمیل Job به پایان رسید.");
  }

  private uploadToBackend(
    files: readonly File[],
    options: ProcessMediaOptions
  ): Promise<unknown> {
    return new Promise((resolve, reject) => {
      let xhr: XMLHttpRequest;
      try {
        xhr = this.xhrFactory();
      } catch (error) {
        reject(error);
        return;
      }

      const formData = new FormData();
      const videos = files.filter(isVideoFile);
      const images = files.filter((file) => !isVideoFile(file));
      if (images.length === 1) {
        const image = images[0]!;
        formData.append("image", normalizeUploadFile(image), image.name);
      } else {
        for (const image of images) {
          formData.append("files", normalizeUploadFile(image), image.name);
        }
      }
      if (videos[0]) {
        formData.append("video", videos[0], videos[0].name);
      }
      formData.append(
        "material_category",
        options.materialCategory?.trim() || "fabric"
      );
      if (options.dimensions) {
        formData.append(
          "dimensions",
          JSON.stringify(options.dimensions)
        );
      }
      if (options.viewOrder) {
        formData.append("view_order", JSON.stringify(options.viewOrder));
      }

      xhr.open("POST", this.endpoint, true);
      xhr.timeout = this.timeoutMs;
      xhr.responseType = "json";
      xhr.setRequestHeader("Accept", "application/json");
      xhr.upload.onprogress = (event) => {
        const uploadedRatio =
          event.lengthComputable && event.total > 0
            ? event.loaded / event.total
            : 0;
        emitProgress(options.onProgress, {
          phase: "uploading",
          percent: 5 + uploadedRatio * 55,
          message:
            files.length > 1
              ? "در حال بارگذاری نماهای محصول"
              : isVideoFile(files[0]!)
                ? "در حال بارگذاری ویدئو"
                : "در حال بارگذاری تصویر"
        });
      };
      xhr.onload = () => {
        if (xhr.status < 200 || xhr.status >= 300) {
          reject(
            new PipelineRequestError(
              `سرویس پردازش با خطای HTTP ${xhr.status} روبه‌رو شد.`,
              xhr.status
            )
          );
          return;
        }
        emitProgress(options.onProgress, {
          phase: "processing",
          percent: 78,
          message: "در حال ساخت هندسه و متریال"
        });
        try {
          const payload =
            xhr.response ??
            (xhr.responseText ? (JSON.parse(xhr.responseText) as unknown) : null);
          if (payload === null) {
            throw new Error("empty response body");
          }
          resolve(payload);
        } catch (error) {
          reject(
            new PipelineRequestError(
              `پاسخ JSON سرویس معتبر نیست: ${
                error instanceof Error ? error.message : String(error)
              }`
            )
          );
        }
      };
      xhr.onerror = () =>
        reject(new PipelineRequestError("اتصال به سرویس پردازش برقرار نشد."));
      xhr.ontimeout = () =>
        reject(new PipelineRequestError("زمان پردازش مدل به پایان رسید."));
      xhr.onabort = () =>
        reject(new PipelineRequestError("بارگذاری لغو شد."));

      emitProgress(options.onProgress, {
        phase: "uploading",
        percent: 5,
        message:
          files.length > 1
            ? "در حال بارگذاری نماهای محصول"
            : isVideoFile(files[0]!)
              ? "در حال بارگذاری ویدئو"
              : "در حال بارگذاری تصویر"
      });
      xhr.send(formData);
    });
  }
}

export const pipelineApiClient = new PipelineApiClient();
