# گزارش نهایی Phase 2 پروژه ARCore

تاریخ ممیزی: ۱۴۰۵/۰۵/۰۶ (2026-07-28)

## نتیجه اجرایی

معماری Phase 2 پیاده‌سازی و به‌صورت زنده تأیید شد:

1. آپلود تصویر، چند تصویر یا ویدئو به‌صورت پیش‌فرض فوراً `HTTP 202` و `job_id` برمی‌گرداند.
2. فرانت‌اند وضعیت job را poll می‌کند و پس از تکمیل، Manifest نهایی را می‌گیرد.
3. زنجیره تولید هندسه اکنون به‌ترتیب `Tripo -> Meshy -> Hugging Face -> Local Sofa Fallback` است.
4. انتخاب رنگ و متریال دسکتاپ قبل از تولید QR در GLB جدید bake می‌شود.
5. برای دارایی bake‌شده، GLB، USDZ و Manifest مستقل با شناسه content-addressed ساخته می‌شود.
6. QR به `/ar/{baked_model_id}` اشاره می‌کند؛ بنابراین موبایل همان پیکربندی انتخاب‌شده را بارگذاری می‌کند.
7. Android از WebXR/Scene Viewer و iOS از Quick Look/USDZ استفاده می‌کند؛ دستگاه ناسازگار پیش‌نمایش ۳۶۰ درجه دریافت می‌کند.

## گزارش سلامت سیستم

```text
==================================================
        ARCORE SYSTEM HEALTH AUDIT REPORT
==================================================
[✓] Backend Pytest Suite: PASSED (151/151 tests)
[✓] Frontend Vitest Suite: PASSED (54/54 tests)
[✓] TypeScript Strict Compilation: PASSED (0 errors)
[✓] Next.js Production Build: PASSED
[✓] E2E API Bridge & Fallback Routing: READY
[✓] WebAR USDZ/SceneViewer Support: VERIFIED
[✓] Docker Compose Validation: PASSED
[✓] Docker & CI/CD Assets: CONFIGURED
==================================================
```

تست زنده نیز انجام شد:

- `GET /health` → `200`
- `POST /api/v1/pipeline/process?sync=true` → `200` و `qa_passed=true`
- `POST /api/v1/pipeline/process` → `202`
- `GET /api/v1/pipeline/jobs/{job_id}` → `completed` و Manifest معتبر
- `POST /api/v1/ar/bake-configured-asset` → `200`
- GLB bake‌شده → `200`, `model/gltf-binary`
- USDZ bake‌شده → `200`, `model/vnd.usdz+zip`
- Manifest bake‌شده → `200`, `application/json`
- `/ar/{baked_model_id}` → `200`

در پایان بررسی log، خطای blocking در backend یا frontend مشاهده نشد. دو server فعلی روی `0.0.0.0:8000` و `0.0.0.0:3000` فعال‌اند.

## تغییرات معماری

### 1. Pipeline غیرمسدودکننده

فایل‌های اصلی:

- `app/services/job_service.py`
- `app/schemas/jobs.py`
- `app/main.py`
- `frontend/lib/apiClient.ts`
- `frontend/app/api/pipeline/jobs/[jobId]/route.ts`

قرارداد پیش‌فرض:

```http
POST /api/v1/pipeline/process
HTTP/1.1 202 Accepted
```

```json
{
  "job_id": "job_<32 hex chars>",
  "status": "processing",
  "created_at": "2026-07-28T..."
}
```

استعلام:

```http
GET /api/v1/pipeline/jobs/{job_id}
```

خروجی شامل `status`، مرحله، درصد پیشرفت، پیام، خطای امن یا Manifest نهایی است. برای تست‌های integration و عملیات ادمین، اجرای مستقیم حفظ شده است:

```http
POST /api/v1/pipeline/process?sync=true
```

Job registry فعلی داخل process و دارای TTL/سقف تعداد job است. به همین دلیل Docker backend عمداً با یک worker اجرا می‌شود. پیش از scale افقی باید registry و queue به Redis/PostgreSQL و worker مستقل منتقل شود.

### 2. Meshy provider

فایل اصلی:

- `app/services/adapters/meshy_adapter.py`

قابلیت‌ها:

- Image-to-3D و Multi-Image-to-3D
- حداکثر چهار نمای ورودی
- PBR فعال
- remesh و topology مثلثی
- `target_polycount` قابل تنظیم بین 30k تا 50k
- درخواست هم‌زمان GLB و USDZ
- polling دارای timeout
- محدودیت حجم، بررسی magic bytes و اعتبارسنجی URL خروجی
- لاگ خطای provider بدون افشای credential

تنظیمات اصلی:

```env
MESHY_API_KEY=
MESHY_BASE_URL=https://api.meshy.ai/openapi/v1
MESHY_MODEL=latest
MESHY_TARGET_POLYCOUNT=40000
MESHY_POLL_INTERVAL_SECONDS=2
MESHY_MAX_POLL_SECONDS=240
```

### 3. Material bake و همگام‌سازی QR

فایل‌های اصلی:

- `app/services/material_bake_service.py`
- `app/schemas/ar_bake.py`
- `frontend/components/ar/ARLauncher.tsx`
- `frontend/app/api/ar/bake-configured-asset/route.ts`

قرارداد:

```http
POST /api/v1/ar/bake-configured-asset
Content-Type: application/json
```

```json
{
  "model_id": "source-model-id",
  "zones": {
    "zone_body": {
      "color": "#8b5e3c",
      "albedo_url": "https://...",
      "normal_url": "https://...",
      "orm_url": "https://..."
    },
    "zone_legs": {
      "color": "#3f2d20"
    }
  }
}
```

فرآیند bake:

1. Manifest و GLB اصلی با `model_id` خوانده می‌شوند.
2. فقط zoneهای معتبر و موجود در scene graph پذیرفته می‌شوند.
3. material هر primitive clone می‌شود تا تغییر یک zone به zone دیگر نشت نکند.
4. رنگ، Albedo، Normal و ORM روی material اعمال می‌شوند.
5. PNG/JPEG/WebP به PNG استاندارد تبدیل می‌شوند.
6. KTX2 با `KHR_texture_basisu` داخل GLB حفظ می‌شود.
7. GLB از نظر ساختار، zone و بودجه QA می‌شود.
8. GLB و USDZ جدید منتشر می‌شوند.
9. Manifest جدید با شناسه `baked_<hash>` ساخته می‌شود.

دریافت server-side تکسچر به originهای صریح محدود شده، redirect دوباره اعتبارسنجی می‌شود و سقف حجم دارد تا مسیر bake به SSRF یا دانلود نامحدود تبدیل نشود.

Presetهای محلی قبلی SVG بودند و برای bake مناسب نبودند. نسخه‌های PNG تولید و MaterialPicker و fallback Manifest به آنها متصل شدند. در نتیجه preset انتخاب‌شده فقط در Canvas دسکتاپ تغییر نمی‌کند و می‌تواند داخل asset موبایل نیز ذخیره شود.

### 4. URL، proxy و Docker

proxyهای Next.js برای موارد زیر اضافه/تکمیل شدند:

- `POST /api/pipeline`
- `GET /api/pipeline/jobs/{job_id}`
- `POST /api/ar/bake-configured-asset`
- `GET /api/models/{model_id}/manifest`

Docker Compose اکنون URLهای داخلی backend را برای process، job polling، USDZ export و material bake تزریق می‌کند. Build args جدید frontend نیز در Dockerfile تعریف شده‌اند.

## وضعیت محیط Python

نسخه‌ها در محیط فعال Anaconda:

```text
Python          3.9.13
numpy           1.24.3
opencv-python   4.10.0
Pillow          10.4.0
httpx           0.28.1
trimesh         4.12.2
pygltflib       1.16.5
gradio_client   1.3.0
```

`requirements.txt` برای محیط تولید pin شده است. در Docker از `opencv-python-headless==4.10.0.84` استفاده می‌شود؛ روی دسکتاپ Anaconda نسخه GUI یعنی `opencv-python` فعال است.

نکته: `pip check` روی base قدیمی Anaconda هنوز conflictهای نامرتبط پروژه مانند TensorFlow/Numba/Spyder قدیمی را گزارش می‌کند. dependencyهای موردنیاز ARCore import و تست شده‌اند، اما برای پاک‌سازی کامل base باید بسته‌های legacy در یک عملیات جداگانه upgrade/remove شوند. طبق محدودیت پروژه virtualenv جدید ایجاد نشد.

## `.env.example` تولید

Schema موردنیاز پارس‌پک و providerها اضافه شده است:

```env
# Providers
TRIPO3D_API_KEY=
MESHY_API_KEY=
HF_TOKEN=

# ParsPack S3-compatible storage
R2_ENDPOINT_URL=https://s3.parspack.com
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
R2_BUCKET_NAME=arcore-assets
R2_PUBLIC_BASE_URL=https://assets.yourdomain.com

# Public origins
NEXT_PUBLIC_API_URL=https://api.yourdomain.com
NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN=https://ar.yourdomain.com
NEXT_PUBLIC_ASSET_URL=https://assets.yourdomain.com
```

Credentialهای write فقط باید در backend باشند و هرگز نباید با prefix `NEXT_PUBLIC_` منتشر شوند.

## مواردی که باید تهیه شود

به‌ترتیب اولویت:

1. **کلید Tripo** برای provider اصلی و benchmark روی SKUهای واقعی.
2. **کلید Meshy** برای failover تجاری، multi-view و خروجی GLB/USDZ.
3. **HF token** فقط برای توسعه/failover سوم؛ Space عمومی SLA تولید ندارد.
4. **VPS لینوکس پارس‌پک**؛ شروع مناسب 4 vCPU/8 GB و برای jobهای هم‌زمان Blender بهتر است 8 vCPU/16 GB باشد.
5. **Object Storage سازگار با S3** با endpoint، access key، secret، bucket و public domain.
6. **دامنه‌های HTTPS** مانند `api.example.ir`، `ar.example.ir` و `assets.example.ir`.
7. **چند دستگاه واقعی** Android دارای ARCore و iPhone/iPad برای acceptance test.

برای MVP کلید LLM متنی لازم نیست. هزینه اصلی باید صرف image-to-3D، object storage/CDN و QA شود.

## محدودیت‌های صادقانه پیش از Production

1. مقیاس 1:1 فقط با AI تک‌عکس قابل تضمین نیست. CAD، ابعاد رسمی سازنده یا marker و QA انسانی لازم است.
2. A4 افقی فقط footprint هم‌صفحه را کالیبره می‌کند؛ ارتفاع باید از marker عمودی یا داده رسمی بیاید.
3. عبارت «تمام مدل‌های گوشی» فنی نیست. دستگاه ناسازگار باید fallback سه‌بعدی بگیرد؛ AR واقعی Android به ARCore و iOS به Quick Look وابسته است.
4. برای scale افقی باید job queue از حافظه process به Redis/database منتقل شود.
5. image تولید backend باید Blender 4.2 و KTX tools را به‌صورت pin‌شده داشته باشد؛ Docker فعلی در نبود آنها fallback امن دارد.
6. هنوز authentication/authorization ادمین، catalogue چندمستاجری، billing، asset lifecycle و analytics QR لازم است.
7. دقت فیزیکی باید روی حداقل 20 تا 50 SKU واقعی و چند اتاق با اندازه‌گیری دستی benchmark شود.

## راهنمای agent بعدی

1. Python باید همچنان با 3.9.13 سازگار بماند؛ از `list[str]` و syntax جدیدتر استفاده نشود.
2. endpoint پیش‌فرض pipeline اکنون `202` است؛ تست‌های قدیمی که Manifest مستقیم می‌خواهند باید `?sync=true` بزنند.
3. ترتیب failover providerها را حفظ کنید: Tripo، Meshy، Hugging Face، fallback محلی.
4. fallback باید همیشه با `geometry_provenance.fallback_used=true` شفاف باشد.
5. برای QR از Manifest bake‌شده استفاده کنید؛ هرگز URL GLB خام را بعد از تغییر material دوباره share نکنید.
6. یک USDZ fixture نامرتبط نباید به‌عنوان خروجی پیکربندی‌شده منتشر شود.
7. قبل از تغییر قرارداد Manifest، parser TypeScript، Pydantic schema، proxy route و تست‌های موبایل را هم‌زمان به‌روزرسانی کنید.
8. فرمان ممیزی مرجع:

```powershell
python scripts/system_audit.py
```

## دستور استقرار پس از تهیه سرویس‌ها

```powershell
docker compose config --quiet
docker compose build
docker compose up -d
docker compose ps
```

Smoke test تولید:

```text
GET  https://api.yourdomain.com/health
POST https://api.yourdomain.com/api/v1/pipeline/process
GET  https://api.yourdomain.com/api/v1/pipeline/jobs/{job_id}
POST https://api.yourdomain.com/api/v1/ar/bake-configured-asset
GET  https://api.yourdomain.com/api/v1/pipeline/manifests/{baked_model_id}
GET  https://assets.yourdomain.com/models/{baked_model_id}.glb
GET  https://assets.yourdomain.com/models/{baked_model_id}.usdz
GET  https://ar.yourdomain.com/ar/{baked_model_id}
```

معیار پذیرش نهایی: MIME صحیح، نبود CORS/hydration/WebGL error، نمایش ۳۶۰ درجه، ورود Android/iOS به دوربین، قفل مقیاس، placement روی کف و انطباق ابعاد با SKU فیزیکی تأییدشده.

---

# Phase 3 — Metric 1:1 Scale, Operator Calibration, and Dimension QA

Completion date: 2026-07-29

## Delivered architecture

The metric-scale path is implemented in
`app/services/geometry/scale_calibrator.py`. It reads the complete glTF scene
graph, including inherited node transforms, and applies a single parent
calibration transform without rebuilding meshes or losing materials, zones, or
binary buffers.

The canonical axis contract is:

- operator `length` -> glTF X -> manifest `width_m`
- operator `height` -> glTF Y -> manifest `height_m`
- operator `width`/depth -> glTF Z -> manifest `depth_m`
- GLB ground plane -> Y=0
- USDZ ground plane -> Z=0 after Blender's Y-up to Z-up conversion
- one scene unit -> one metre

The origin is moved to the bottom centre of the final world-space bounding box.
This gives Android Scene Viewer and Apple Quick Look a stable floor-placement
pivot. The raw node hierarchy remains under `metric_calibration_root`, whose
extras record the operator dimensions, scale factors, units, and grounding
contract.

The production implementation uses exact per-axis scaling. This is intentional:
operator dimensions are authoritative and can correct an AI provider that
returns the wrong aspect ratio. The trade-off is that incorrect operator data
can geometrically distort a generated asset, so dimension entry is validated
and the final result is independently measured by QA.

## API contract

Both routes accept the same multipart contract:

```http
POST /api/v1/pipeline/process
POST /api/v1/products
```

`dimensions` is a JSON form field:

```json
{
  "length": 220,
  "width": 128,
  "height": 94,
  "unit": "cm"
}
```

The default response remains `202 Accepted`; `?sync=true` remains available for
integration tests and operator/admin workflows. Operator dimensions are carried
into the background job and are returned by
`GET /api/v1/pipeline/jobs/{job_id}` through the completed manifest.

Example calibrated response metadata:

```json
{
  "dimensions": {
    "width_m": 2.2,
    "height_m": 0.94,
    "depth_m": 1.28
  },
  "qa_passed": true,
  "qa_status": "passed",
  "scale_qa": {
    "tolerance_ratio": 0.05,
    "within_tolerance": true,
    "expected_dimensions": {
      "width_m": 2.2,
      "height_m": 0.94,
      "depth_m": 1.28
    },
    "measured_dimensions": {
      "width_m": 2.2,
      "height_m": 0.94,
      "depth_m": 1.28
    },
    "variance_ratios": {
      "width_ratio": 0.0,
      "height_ratio": 0.0,
      "depth_ratio": 0.0
    },
    "ground_axis": "Y",
    "ground_offset_m": 0.0
  }
}
```

Any axis whose relative variance is greater than 5% produces
`qa_status: "scale_warning"` and detailed per-axis variance. A scale warning is
visible and actionable but does not make an otherwise valid asset disappear;
hard geometry, payload, texture, and structural QA failures still block
delivery.

Operator dimensions take precedence over A4 calibration. The A4 workflow
remains available only when explicit operator dimensions are absent, because a
floor-coplanar A4 sheet cannot reliably determine furniture height.

## GLB and USDZ preservation

Calibration is applied immediately after the provider output and before Blender
zoning. The post-Blender GLB is measured again. USDZ is generated from that
calibrated final GLB, never from an uncalibrated provider-side USDZ. Configured
asset baking also preserves `dimensions`, `qa_status`, and `scale_qa`.

Live validation on the local fallback sofa with operator input
`220 x 128 x 94 cm` produced:

```text
GLB minimum (m):  (-1.1000000, 0.0000000, -0.6400000)
GLB maximum (m):  ( 1.1000000, 0.9400000,  0.6400000)
GLB extents (m):  ( 2.2000000, 0.9400000,  1.2800000)

USD metersPerUnit: 1.0
USD upAxis:        Z
USD extents (m):  (2.2000000, 1.2800000, 0.9400000)
USD ground:        Z=0
```

The live Hugging Face Space returned an upstream Gradio `AppError`. The backend
logged the provider name, endpoint, exception type, message, and traceback,
then transparently used the furniture fallback. The manifest exposed
`provider: "mock"`, `fallback_used: true`, and the provider error instead of
silently claiming an AI-generated result.

## Frontend operator workflow

The Persian RTL dashboard now has optional numeric inputs for length, width, and
height in centimetres. All three values must be supplied together. They are
validated client-side, forwarded through the same-origin Next.js proxy, parsed
again by Pydantic, and finally revalidated by `ScaleCalibrator`.

The strict TypeScript manifest parser supports the new scale QA metadata while
remaining backward-compatible with older manifests that do not contain
`qa_status` or `scale_qa`. A `scale_warning` is shown in the operator UI rather
than being hidden.

## Toolchain review

Recommended production order:

1. **glTF scene transforms + Blender 4.2 LTS** — best authoritative path for
   preserving hierarchy, zoning, modifiers, UVs, materials, animations, and
   GLB/USDZ parity.
2. **pygltflib + the internal scene-bound evaluator** — best lightweight path
   for deterministic metadata/transform edits without a Blender process.
3. **trimesh** — excellent independent geometry QA and inspection tool, but it
   should not be the primary production GLB round-trip exporter because complex
   glTF materials, extensions, and node semantics can be lost.

Current tools remain appropriate:

- Tripo3D/Meshy provide geometry; they must not be trusted for physical scale.
- Blender is the authoritative zoning, grounding, and USDZ conversion tool.
- `pygltflib` is suitable for structural glTF mutation.
- `trimesh` is suitable as an independent validation oracle.
- `gltf-transform` plus `toktx`/KTX-Software is the strongest current path for
  mesh optimization, KTX2 UASTC/ETC1S, and `KHR_texture_basisu`.
- ParsPack S3 is suitable for immutable public assets when fronted by HTTPS/CDN.

The main architectural bottleneck is no longer scale calculation; it is
process-local job execution. Before horizontal scaling, replace the in-memory
job registry/background tasks with a durable PostgreSQL job table, Redis-backed
queue, and dedicated Blender workers. Use content-addressed immutable asset
keys, idempotency keys, distributed job locks, retries with backoff, and
provider circuit breakers.

For a higher-end future geometry pipeline, OpenUSD can become the internal
authoring representation while GLB/USDZ remain delivery formats. This is useful
for large catalogues and non-destructive variants, but it is unnecessary
complexity for the current MVP.

## ParsPack Linux VPS prerequisites

Install or provide these system/runtime dependencies before production:

- Docker Engine with Compose v2, or Python 3.9-compatible runtime and Node.js
  20+ if deploying without containers
- Blender 4.2 LTS headless
- KTX-Software (`toktx`) and Basis Universal (`basisu`)
- FFmpeg with MP4/WebM codecs for video keyframe extraction
- `libglib2.0-0`, `libgomp1`, `libxrender1`, `libxi6`, `libxkbcommon0`,
  `libsm6`, `libgl1`, `ca-certificates`, and timezone data
- reverse proxy such as Caddy or Nginx with valid TLS certificates
- S3 credentials and bucket CORS for the final `.com` asset origin
- optional Redis and PostgreSQL for the production job architecture
- monitoring/log shipping and disk cleanup for temporary Blender files

Blender, FFmpeg, `toktx`, and `basisu` should be pinned and verified during the
container build. Production should fail readiness if an authoritative binary is
missing; fixture fallback should be explicitly disabled or limited to a
separate demo environment.

## Production environment schema

The canonical `.env.example` now uses strict HTTPS `.com` origins:

```env
TRIPO3D_API_KEY=
MESHY_API_KEY=
HF_TOKEN=

R2_ENDPOINT_URL=https://s3.parspack.com
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
R2_BUCKET_NAME=arcore-assets
R2_PUBLIC_BASE_URL=https://assets.yourdomain.com

NEXT_PUBLIC_API_URL=https://api.yourdomain.com
NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN=https://ar.yourdomain.com
NEXT_PUBLIC_ASSET_URL=https://assets.yourdomain.com

QA_SCALE_TOLERANCE_RATIO=0.05
ENABLE_USDZ_EXPORT=true
```

## Phase 3 verification

```text
Backend pytest:               160/160 passed
Frontend Vitest:               56/56 passed
TypeScript strict compilation: 0 errors
Python Ruff:                   passed
Next.js production build:      passed
Standalone production start:   passed without Next.js warnings
Docker Compose validation:     passed
System audit:                  passed
Live calibrated GLB:           exact within floating-point tolerance
Live calibrated USDZ:          metresPerUnit=1, Z-up, exact dimensions
```

Test coverage added for exact 2.20 x 1.28 x 0.94 metre output, bottom-centre
grounding, invalid dimensions, independent tolerance QA, warning behavior,
pipeline metadata, `/api/v1/products`, frontend upload propagation, and strict
manifest parsing.

## Liara OAT production profile

The OAT deployment profile now targets Ubuntu 22.04 on a 4 vCPU / 8 GB Liara
VPS with Liara S3-compatible Object Storage:

- `docker-compose.prod.yml` isolates FastAPI, Next.js, Nginx, and a private
  Blender worker.
- `MAX_BLENDER_WORKERS` is schema-limited to exactly `1`.
- zoning and product-specific USDZ export both execute through the same
  authenticated Blender worker and shared single-process semaphore.
- the Blender image pins Blender `4.2.23` and verifies the official archive
  SHA-256 during the build.
- Nginx terminates Let's Encrypt TLS for `api`, `ar`, and `assets`, forces the
  GLB/USDZ MIME contracts, permits range requests, and adds wildcard asset
  CORS.
- `.env.production.example` exposes the Liara S3 endpoint, provider, domain,
  timeout, retry, and worker isolation settings without committing secrets.
- `setup_server.sh` installs a reversible `systemd-resolved` DNS drop-in,
  applies Docker daemon DNS, installs Docker/Certbot, validates A records,
  tests Nginx configuration, deploys the stack, and checks public headers.
- Tripo upload, polling, and model download requests use bounded timeouts and
  exponential retry for transient failures. Task creation avoids unsafe
  generic retries that could create duplicate billable generation jobs.
- `scripts/benchmark_skus.py` runs 10-20 SKUs sequentially, polls asynchronous
  jobs, verifies HTTPS/MIME/CORS and payload gates, tracks fallback rate, and
  emits JSON/CSV acceptance evidence.

OAT intentionally disables USDZ fixture fallback. A failed export must fail
the product job instead of presenting a different furniture model to iOS
users. Geometry fallback remains enabled for operational continuity but is
explicitly measured by the benchmark and cannot satisfy the default 80%
primary-Tripo acceptance gate.

The complete operator runbook is `docs/LIARA_OAT_DEPLOYMENT.md`.

### `.ir` and restricted egress hardening

The production template now uses `api.yourdomain.ir`, `ar.yourdomain.ir`,
and `assets.yourdomain.ir`. The bootstrap waits for all three A records to
resolve to the VPS IP (configurable 15-minute timeout) and retries Let's
Encrypt HTTP-01 issuance four times with DNS rechecks. Tripo egress accepts
an optional `TRIPO_PROXY_URL` HTTP(S) CONNECT proxy; blank means direct
egress. This handles a provider-side Iran egress block without changing
application code, but it does not bypass provider policy by itself.

### Liara OAT verification

```text
Backend pytest:                 187/187 passed
Frontend Vitest:                 65/65 passed
TypeScript strict compilation:   0 errors
Python Ruff:                     passed
Production Compose render:       passed
Ubuntu bootstrap shell syntax:   passed
Nginx container preflight:       enforced by setup_server.sh
```

Docker Desktop was not running on the Windows development host, so the local
Nginx container was not started. The server bootstrap executes
`nginx -t` after the certificate exists and before application images are
built or the public stack is started.
## 2026-08-11 — Mobile AR delivery and reusable model library

The production OAT path now keeps the mobile AR route same-origin for both the
manifest and the binary assets. `GET /api/v1/pipeline/manifests/{model_id}`
reads the immutable manifest through the authenticated `StorageService` rather
than returning a redirect to the Liara public endpoint. The Next.js mobile
viewer always uses `/api/models/{modelId}/manifest`; geometry and textures are
served through the existing `/api/assets/*` proxy when asset proxying is
enabled. This removes the cross-origin redirect that appeared as `Failed to
fetch` after the desktop job had already completed.

`GET /api/v1/products` and the same-origin `/api/models` proxy expose a bounded,
newest-first catalog of QA-approved manifests. The dashboard now includes a
“مدل‌های ذخیره‌شده” library, so a previously uploaded model can be selected
from Liara S3 without spending another Tripo credit or rerunning Blender.

The upload workflow includes four explicit slots (front, left, back, right).
The client sends `view_order` and the API validates/reorders these views before
calling Tripo's native `multiview_to_model` contract. Tripo receives four
positional slots, and more than four unlabelled inputs are safely bounded to
the first four instead of silently falling through to a fallback. Image
autofix is enabled by default. P1 remains capped at 20,000 faces as required by
the provider; a higher-fidelity production profile can switch to Tripo v3.1
with `TRIPO3D_GEOMETRY_QUALITY=detailed` after payload and credit benchmarking.

The source photo used in the OAT screenshot is a close single front view with
clutter and protective wrapping. It cannot determine chair depth or hidden
surfaces reliably; use the four slots with a fixed camera height, consistent
lighting, a clean neutral background, and the product fully in frame.
