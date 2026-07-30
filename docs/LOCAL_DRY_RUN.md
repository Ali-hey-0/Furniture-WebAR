# اجرای تست محلی یک محصول

این مسیر برای تست یک صندلی، میز یا مبل واقعی قبل از خرید دامنه و S3 است.
درخواست واقعی Tripo اعتبار مصرف می‌کند؛ برای تست بدون هزینه از
`--preflight-only` یا حالت fallback استفاده کنید.

## قرارداد ابعاد

ابعاد به‌صورت فیلد multipart با JSON زیر ارسال می‌شود:

```json
{"length":220,"width":128,"height":94,"unit":"cm"}
```

در backend، `length` به محور X، `height` به محور Y و `width/depth` به محور
Z نگاشت می‌شود. `ScaleCalibrator` مقیاس هر محور را جداگانه محاسبه می‌کند تا
ابعاد دقیق شوند، سپس X و Z را مرکز کرده و کمینه Y را به صفر منتقل می‌کند.
بنابراین نسبت‌ها از روی ابعاد واقعی اپراتور اصلاح می‌شوند، اما mesh در هر
محور به‌صورت کنترل‌شده scale می‌شود و pivot روی کف قرار می‌گیرد. نتیجه GLB
با واحد متر ذخیره می‌شود و USDZ از همین GLB کالیبره‌شده صادر می‌شود.

## ۱. آماده‌سازی فایل‌ها

تصاویر را در پوشه `test_assets/` بگذارید. برای چندنما، نام‌ها و ترتیب زیر
را رعایت کنید:

```text
test_assets/
  chair_front.jpg
  chair_left.jpg
  chair_back.jpg
  chair_right.jpg
```

برای یک عکس فقط `chair_hero.jpg` کافی است. عکس A4 یا marker را در این
تصاویر قرار ندهید؛ ابعاد فقط از فیلد `dimensions` ارسال می‌شوند.

## ۲. اجرای backend

ابتدا template محلی را کپی کرده و مقدار `TRIPO3D_API_KEY` را فقط در فایل
نادیده‌گرفته‌شده `.env.local-oat` وارد کنید:

```powershell
Copy-Item .env.local-oat.example .env.local-oat
```

سپس در PowerShell:

```powershell
python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --env-file .env.local-oat
```

اگر هنوز نمی‌خواهید اعتبار Tripo مصرف شود، قبل از اجرا متغیرهای محیطی همان
فرآیند را به حالت زیر تنظیم کنید:

```powershell
$env:TRIPO3D_API_KEY = ""
$env:FALLBACK_TO_MOCK = "true"
```

بررسی سلامت:

```powershell
curl.exe http://127.0.0.1:8000/health
```

## ۳. اجرای frontend

برای تست فقط روی همان کامپیوتر:

```powershell
$env:PIPELINE_API_URL = "http://127.0.0.1:8000/api/v1/pipeline/process"
npm --prefix frontend run dev
```

## ۴. تست پیش‌پرواز بدون ارسال

```powershell
python scripts/local_dry_run.py `
  --assets-dir test_assets `
  --length-cm 90 --width-cm 60 --height-cm 85 `
  --preflight-only
```

## ۵. اجرای واقعی یک محصول

این فرمان یک درخواست synchronous ارسال می‌کند، manifest را می‌گیرد و QR
PNG را در `artifacts/dry-run/qr.png` می‌سازد:

```powershell
python scripts/local_dry_run.py `
  --assets-dir test_assets `
  --length-cm 90 --width-cm 60 --height-cm 85 `
  --base-url http://127.0.0.1:8000 `
  --mobile-origin http://127.0.0.1:3000
```

برای حالت asynchronous، `POST /api/v1/pipeline/process` بدون
`sync=true`، `job_id` برمی‌گرداند و اسکریپت وضعیت
`GET /api/v1/pipeline/jobs/{job_id}` را poll می‌کند.

## ۶. تست AR روی موبایل با HTTPS

برای Quick Look و Scene Viewer از IP خام یا HTTP LAN استفاده نکنید. سریع‌ترین
مسیر موقت، دو tunnel با ngrok است:

```powershell
ngrok start --all --config deploy/ngrok.local.yml
```

یک URL برای frontend پورت 3000 و یک URL برای backend پورت 8000 دریافت
می‌کنید. سپس frontend را با URLهای HTTPS همان session دوباره اجرا کنید:

```powershell
$env:NEXT_PUBLIC_MOBILE_VIEWER_ORIGIN = "https://<frontend-ngrok-host>"
$env:NEXT_PUBLIC_ASSET_URL = "https://<backend-ngrok-host>"
$env:PIPELINE_API_URL = "http://127.0.0.1:8000/api/v1/pipeline/process"
npm --prefix frontend run dev
```

بعد اسکریپت را با origin عمومی اجرا کنید:

```powershell
python scripts/local_dry_run.py `
  --assets-dir test_assets `
  --length-cm 90 --width-cm 60 --height-cm 85 `
  --mobile-origin https://<frontend-ngrok-host>
```

QR باید به مسیر زیر اشاره کند:

```text
https://<frontend-ngrok-host>/ar/<model_id>
```

صفحه موبایل manifest را از proxy فرانت‌اند می‌خواند و GLB/Texture/USDZ را
از tunnel backend دریافت می‌کند. اگر فقط tunnel فرانت‌اند باز باشد، صفحه
ممکن است load شود اما فایل سه‌بعدی روی موبایل قابل دریافت نخواهد بود.

Cloudflare Tunnel نیز قابل استفاده است، اما برای تست سریع ngrok ساده‌تر
است. در هر دو حالت، URLهای HTTPS باید تا پایان تست ثابت بمانند.
