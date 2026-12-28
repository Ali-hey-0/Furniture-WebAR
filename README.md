<div align="center">

# 🛋️ Furniture WebAR

### From furniture photos to measurable, customizable 3D products, viewed in your own room.
No app to install. Just a link or a QR code.

[![Stars](https://img.shields.io/github/stars/Ali-hey-0/Furniture-WebAR?style=social)](https://github.com/Ali-hey-0/Furniture-WebAR/stargazers)
[![Forks](https://img.shields.io/github/forks/Ali-hey-0/Furniture-WebAR?style=social)](https://github.com/Ali-hey-0/Furniture-WebAR/forks)

![Python](https://img.shields.io/badge/Python-3.9-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white)
![Three.js](https://img.shields.io/badge/Three.js-000000?logo=threedotjs&logoColor=white)
![Blender](https://img.shields.io/badge/Blender-4.2+-F5792A?logo=blender&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)

**A self-hostable WebAR pipeline for furniture catalogs.**

[Quick start](#-quick-start) · [Features](#-features) · [Architecture](#-how-it-works) · [API](#-api) · [Configuration](#%EF%B8%8F-configuration) · [Deployment](#-production-deployment) · [فارسی](#-فارسی)

<img src="docs/images/dashboard.png" alt="Furniture configurator with a live 3D preview (Persian UI)" width="100%">

<sub>The configurator running locally with the built-in fallback model, without any API key.</sub>

</div>

---

## 📑 Table of contents

- [Why this project?](#-why-this-project)
- [Screenshots](#-screenshots)
- [Features](#-features)
- [How it works](#-how-it-works)
- [AR compatibility](#-ar-compatibility)
- [Quick start](#-quick-start)
- [API](#-api)
- [Configuration](#%EF%B8%8F-configuration)
- [Development and testing](#-development-and-testing)
- [Production deployment](#-production-deployment)
- [Benchmarks](#-benchmarks-and-acceptance-testing)
- [Project structure](#-project-structure)
- [Troubleshooting](#-troubleshooting)
- [Limitations](#%EF%B8%8F-current-status-and-limitations)
- [Roadmap](#-roadmap)
- [Contributing](#-contributing)
- [Security](#-security)

## 💡 Why this project?

Online furniture shoppers ask two questions: **“Will it fit?”** and **“How will it look in my color?”**

Furniture WebAR brings the whole workflow into one repository:

| Stage | What happens |
|---|---|
| **Upload** | Images, ordered front/left/back/right views, or an MP4/WebM video |
| **Reconstruct** | A 3D provider chain, or a clearly labelled local fallback |
| **Calibrate** | Real dimensions are applied and the model sits on a floor pivot |
| **Configure** | Body and legs become separate material zones with PBR textures |
| **Validate** | Geometry, textures, payload size, dimensions and MIME types are checked |
| **Deliver** | GLB/USDZ assets and a shareable viewer link |

### Use cases

| | |
|---|---|
| 🛒 **E-commerce configurator** | Rotate a product and compare materials before buying |
| 📏 **True-scale room preview** | Place calibrated furniture in a real room |
| 🎨 **Material studio** | Switch body and leg finishes and bake downloadable assets |
| 🏭 **3D catalog production** | Turn photos into reviewed, measurable assets |

## 📸 Screenshots

<table>
<tr>
<td align="center" width="50%"><img src="docs/images/mobile-viewer.png" alt="Mobile viewer with model dimensions" width="300"><br><sub>Mobile viewer with real dimensions</sub></td>
<td align="center" width="50%"><img src="docs/images/marker.png" alt="Printable Hiro marker page" width="300"><br><sub>Printable marker for phones without native AR</sub></td>
</tr>
</table>

## ✨ Features

### 🧠 3D reconstruction
- JPG, JPEG, JFIF, PNG and WebP inputs, up to **8 source images**
- Native front/left/back/right view ordering
- MP4 and WebM keyframe extraction, selecting sharp and visually diverse frames
- Provider fallback chain: **Tripo3D → Meshy → Hugging Face → local fallback**
- Geometry provenance recorded in every manifest

### ⚙️ Asset pipeline
- FastAPI backend with interactive OpenAPI docs
- Asynchronous jobs with progress polling and TTL
- Local or S3-compatible object storage
- Private Blender worker for zoning and USDZ export
- Content-addressed baked GLB, USDZ and manifest outputs
- PBR albedo, normal and ORM maps
- KTX2/UASTC support with explicit PNG fallback

### 📐 Measured placement
- Operator dimensions in centimetres
- Independent X, Y and Z scaling
- Bottom-centre pivot with the floor at `Y = 0`
- Measured dimensions and per-axis variance in the manifest
- Default 5% scale tolerance and publish-time quality gates

### 🖥 Frontend
- Next.js 16 and React 19 configurator
- Real-time 3D preview with React Three Fiber
- Persian, right-to-left interface with light and dark themes
- Performance overlay (FPS, GPU textures, model size)

## 🔄 How it works

```mermaid
flowchart LR
    classDef input fill:#dbeafe,stroke:#2563eb,color:#1e3a5f
    classDef process fill:#ede9fe,stroke:#7c3aed,color:#3b0764
    classDef output fill:#dcfce7,stroke:#16a34a,color:#14532d
    U[Photo / Views / Video] --> F[Next.js configurator]
    F --> A[FastAPI]
    A --> J[Async job]
    J --> G[3D provider chain]
    G -->|GLB| C[Scale calibration]
    C --> B[Blender worker]
    B --> P[PBR material baking]
    P --> Q[Quality gate]
    Q --> S[(Local / S3 storage)]
    S --> M[Validated manifest]
    M --> AR[Android / iOS / 360 / Marker]
    class U,F input
    class A,J,G,C,B,P,Q,S,M process
    class AR output
```

## 📱 AR compatibility

| Mode | Devices | Experience |
|---|---|---|
| Google Scene Viewer | ARCore-compatible Android | Native floor placement |
| Apple Quick Look | iPhone and iPad | Native placement (needs USDZ export) |
| `<model-viewer>` | Modern browsers | Touch-controlled 360° view |
| AR.js marker | Browsers with camera access | Printed 18 cm Hiro marker |

The app falls back to the next mode instead of claiming every phone supports native AR.
Camera and native AR features on phones require **trusted HTTPS**.

## 🚀 Quick start

### Prerequisites
- **Docker** with Compose v2 (recommended), or
- **Python 3.9** and **Node.js 20.9+**
- Optional: **Blender 4.2+** for zoning and USDZ export
- Optional: a Tripo3D, Meshy or Hugging Face credential

### Run with Docker (no API key needed)

```bash
git clone https://github.com/Ali-hey-0/Furniture-WebAR.git
cd Furniture-WebAR
touch .env          # PowerShell: New-Item .env
docker compose up --build backend frontend
```

| Service | URL |
|---|---|
| Web app | http://localhost:3000 |
| Backend | http://localhost:8000 |
| API docs | http://localhost:8000/docs |

> [!IMPORTANT]
> Keep `.env` empty for the demo. `.env.example` is a **production template**: its placeholder domains and four-view requirement will break a local run.

> [!NOTE]
> Without a provider key you get a placeholder sofa, marked as fallback. It demonstrates the pipeline, not reconstruction quality. Do not present it as a reconstruction of a real product.

### Use real 3D reconstruction

Add a credential to `.env` and restart:

```dotenv
TRIPO3D_API_KEY=your_key
MESHY_API_KEY=your_key
HF_TOKEN=your_token
```

### Your first model
1. Open http://localhost:3000.
2. Upload a product photo, four views, or a video.
3. Enter the real dimensions in centimetres.
4. Start reconstruction and wait for the job to finish.
5. Inspect the model and change materials.
6. Open the viewer link or QR code on your phone.

For a one-product walkthrough see [LOCAL_DRY_RUN.md](docs/LOCAL_DRY_RUN.md).

## 🔌 API

Interactive documentation: `/docs`

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/health` | Health check |
| `POST` | `/api/v1/pipeline/process` | Submit image, views or video |
| `GET` | `/api/v1/pipeline/jobs/{job_id}` | Job status and progress |
| `GET` | `/api/v1/pipeline/manifests/{model_id}` | Retrieve a manifest |
| `GET` | `/api/v1/products` | List stored QA-approved models |
| `POST` | `/api/v1/ar/bake-configured-asset` | Bake selected material zones |
| `POST` | `/api/v1/ar/export-usdz` | Convert GLB to USDZ |
| `POST` | `/api/v1/geometry/generate` | Generate provider-backed geometry |
| `POST` | `/api/v1/geometry/process-zones` | Process mesh zones with Blender |
| `POST` | `/api/v1/textures/compress` | Compress or validate PBR maps |

### Examples

**Single image, asynchronous** (returns `202` and a `job_id`):

```bash
curl -X POST http://localhost:8000/api/v1/pipeline/process -F "image=@sofa.jpg"
curl http://localhost:8000/api/v1/pipeline/jobs/<job_id>
```

**Four views with dimensions**, waiting for the result:

```bash
curl -X POST "http://localhost:8000/api/v1/pipeline/process?sync=true" \
  -F "files=@front.jpg" -F "files=@left.jpg" -F "files=@back.jpg" -F "files=@right.jpg" \
  -F 'view_order=["front","left","back","right"]' \
  -F 'dimensions={"length":220,"width":95,"height":85,"unit":"cm"}'
```

**Video:**

```bash
curl -X POST "http://localhost:8000/api/v1/pipeline/process?sync=true" \
  -F "video=@sofa.mp4;type=video/mp4"
```

In `dimensions`, `length` is left to right (X), `width` is depth (Z) and `height` is height (Y).

<details>
<summary><b>Sample manifest (shortened)</b></summary>

```json
{
  "model_id": "647e58f8485d4870bddc58a7a98da84f",
  "geometry_url": "http://localhost:8000/static/models/.../geometry/model.glb",
  "usdz_url": null,
  "dimensions": { "width_m": 2.2, "height_m": 0.85, "depth_m": 0.95 },
  "geometry_provenance": {
    "provider": "mock",
    "fallback_used": true,
    "source_count": 4,
    "metric_scale_source": "operator_dimensions"
  },
  "payload_size_mb": 0.45,
  "qa_passed": true
}
```

</details>

**Viewer pages:** `/ar/{model_id}` (progressive viewer), `/ar/{model_id}/marker` (marker mode), `/ar/marker` (printable marker).

## ⚙️ Configuration

Settings are read from environment variables or `.env`.

| Variable | Default | Description |
|---|---|---|
| `FALLBACK_TO_MOCK` | `true` | Use the local fallback when providers are unavailable |
| `REQUIRE_FOUR_VIEWS` | `false` | Require four labelled views |
| `REQUIRE_OPERATOR_DIMENSIONS` | `false` | Require real dimensions |
| `QA_SCALE_TOLERANCE_RATIO` | `0.05` | Allowed scale variance |
| `MAX_UPLOAD_BYTES` | 10 MiB | Image upload limit |
| `MAX_VIDEO_UPLOAD_BYTES` | 50 MiB | Video upload limit |
| `MAX_INPUT_VIEWS` | `8` | Maximum source images |
| `ENABLE_USDZ_EXPORT` | `false` | Export USDZ for iOS (needs Blender) |
| `BLENDER_EXECUTABLE_PATH` | `blender` | Path to Blender |
| `STORAGE_BACKEND` | `auto` | `auto`, `local`, `s3` or `r2` |
| `PIPELINE_JOB_TTL_SECONDS` | `3600` | How long jobs are retained |

<details>
<summary><b>Geometry providers</b></summary>

```dotenv
TRIPO3D_API_KEY=
TRIPO3D_MODEL_VERSION=P1-20260311
TRIPO3D_FACE_LIMIT=20000
TRIPO3D_TEXTURE_QUALITY=extreme
MESHY_API_KEY=
MESHY_MODEL=latest
HF_TOKEN=
HUGGINGFACE_SPACE_ID=stabilityai/TripoSR
```

</details>

<details>
<summary><b>S3-compatible storage</b></summary>

```dotenv
STORAGE_BACKEND=s3
S3_ENDPOINT_URL=https://storage.example.com
S3_ACCESS_KEY_ID=
S3_SECRET_ACCESS_KEY=
S3_BUCKET_NAME=arcore-assets
S3_PUBLIC_BASE_URL=https://assets.example.com
S3_REGION=auto
S3_ADDRESSING_STYLE=virtual
```

</details>

<details>
<summary><b>WebAR delivery (public domains)</b></summary>

```dotenv
CORS_ALLOWED_ORIGINS=https://ar.example.com
AR_BAKE_ALLOWED_ASSET_ORIGINS=https://ar.example.com,https://assets.example.com
NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN=https://ar.example.com
NEXT_PUBLIC_ASSET_URL=https://assets.example.com
NEXT_PUBLIC_API_URL=https://api.example.com
```

`NEXT_PUBLIC_*` values are visible in the browser. Never put secrets in them.

</details>

## 🛠 Development and testing

**Backend (Python 3.9):**

```bash
python3.9 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
touch .env
uvicorn app.main:app --reload
```

**Frontend (second terminal):**

```bash
cd frontend
npm ci
npm run dev
```

**Checks:**

```bash
# Backend
python -m pytest -q
ruff check app scripts tests calibrate_a4.py pbr_pipeline.py

# Frontend
cd frontend
npm run typecheck
npm test
npm run build
```

## 🚢 Production deployment

```bash
cp .env.production.example .env.production   # replace every domain and key
chmod 600 .env.production
docker compose --env-file .env.production -f docker-compose.prod.yml up -d --build
```

The production setup includes FastAPI, Next.js, a private Blender worker, Nginx/TLS routing, S3-compatible storage, read-only containers, resource limits and health checks.

**Before launch, test:**

- [ ] GLB and USDZ delivery with correct MIME types
- [ ] Asset CORS and HTTPS
- [ ] Camera permission on the real domain
- [ ] One ARCore-compatible Android device
- [ ] One iPhone or iPad
- [ ] Hiro marker printed at 100% scale
- [ ] Real dimensions for representative furniture
- [ ] 10–20 benchmark products

**Runbooks:** [VPS deployment](docs/LIARA_OAT_DEPLOYMENT.md) · [WebAR compatibility](docs/WEBAR_COMPATIBILITY_FALLBACK.md) · [Local dry run](docs/LOCAL_DRY_RUN.md) · [Photography protocol (FA)](docs/OAT_PHOTOGRAPHY_PROTOCOL_FA.md)

## 📊 Benchmarks and acceptance testing

```bash
cp benchmark/skus.example.csv benchmark/skus.csv
python3 scripts/benchmark_skus.py \
  --csv benchmark/skus.csv \
  --api-url https://api.example.com
```

Suggested acceptance gates: end-to-end success and QA pass rate, provider success without fallback, payload size, asset reachability, MIME/CORS correctness, measured scale and mobile placement accuracy. The runner is sequential to respect the single Blender worker.

## 🗂 Project structure

```text
app/
  main.py          FastAPI routes and lifecycle
  schemas/         API contracts
  services/        Reconstruction, scaling, Blender, QA, storage
frontend/
  app/             Next.js routes and API proxies
  components/      Viewer, AR launchers, material UI
  lib/             API client and manifest parsing
  store/           Zustand configurator state
  tests/           Vitest suite
tests/             Pytest suite
scripts/           Benchmarking and local dry-run utilities
benchmark/         Example acceptance CSV
docs/              Deployment and compatibility guides
viewer_poc/        Standalone WebAR proof of concept
```

## 🧯 Troubleshooting

| Problem | Fix |
|---|---|
| `422` asking for four views | `REQUIRE_FOUR_VIEWS=true` is set. Remove it from `.env` |
| Permission error on upload (Linux, Docker) | `sudo chown -R 10001:10001 app/storage` |
| `415` for a video | Send MP4 or WebM with the matching content type |
| Always getting the same sofa | No provider succeeded. Check keys and `provider_errors` in the manifest |
| No native AR on the phone | Use HTTPS and an ARCore device or iPhone, or use marker mode |
| No USDZ on iOS | Set `ENABLE_USDZ_EXPORT=true` and install Blender |

## ⚠️ Current status and limitations

This is a strong **MVP and research platform**, not a measurement-certified production system.

- AI-generated geometry may need human review.
- Provider PBR quality depends on the input photos.
- True 1:1 placement needs accurate operator or CAD dimensions.
- Marker AR has no environment meshing or occlusion.
- Marker accuracy depends on print scale, lighting and camera.
- Jobs are kept in memory; scaling out needs a durable queue.
- Authentication, multi-tenancy, billing, moderation and analytics are not included.

## 🗺 Roadmap

- [ ] Durable job queue (Redis / PostgreSQL)
- [ ] Authentication and multi-user catalogs
- [ ] English UI alongside Persian
- [ ] More PBR material presets
- [ ] Real-device AR compatibility matrix
- [ ] Hosted live demo

## 🤝 Contributing

Contributions are welcome. Good starting points: reconstruction quality, provider resilience, distributed jobs, material presets, device testing, accessibility and translations.

Before opening a pull request:
1. Keep API and manifest changes backward-compatible.
2. Update Pydantic and TypeScript contracts together.
3. Add focused backend or frontend tests.
4. Run the checks above.
5. Never commit API keys or storage credentials.

## 🔐 Security

Never publish `.env`, `.env.production`, access keys, provider tokens or worker secrets. Keep credentials server-side. Please report vulnerabilities privately to the maintainer instead of opening a public issue.

## 🇮🇷 فارسی

<div dir="rtl">

<p><b>Furniture WebAR</b> عکس یا ویدیوی مبلمان را به مدل سه‌بعدی قابل شخصی‌سازی تبدیل می‌کند. مشتری جنس و رنگ را تغییر می‌دهد و محصول را بدون نصب برنامه، در مرورگر گوشی و فضای خانه‌اش می‌بیند.</p>

<p><b>امکانات اصلی:</b></p>
<ul>
<li>ساخت مدل از یک عکس، چهار نما یا ویدیو</li>
<li>اعمال ابعاد واقعی و کنترل کیفیت خودکار</li>
<li>تغییر متریال بدنه و پایه‌ها</li>
<li>واقعیت افزوده در اندروید و iOS، با نمای ۳۶۰ درجه و نشانگر چاپی به‌عنوان جایگزین</li>
<li>رابط کاربری فارسی و راست‌چین</li>
</ul>

<p>برای اجرای آزمایشی به کلید API نیاز ندارید. یک فایل خالی به نام <code>.env</code> بسازید و دستورهای بخش <a href="#-quick-start">Quick start</a> را اجرا کنید.</p>

</div>

---

<div align="center">

**اگر این پروژه برایت مفید بود، یک ⭐ بده.**
If this project helps you, a star helps others find it.

Built by [Ali Heydari](https://github.com/Ali-hey-0) · [Blog](https://abedini.me/fa)

</div>
