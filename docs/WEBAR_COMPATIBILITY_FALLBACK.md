# WebAR device compatibility and fallback architecture

The mobile viewer uses progressive enhancement. A device is never forced to
install Google Play Services for AR merely to inspect the product.

## Runtime tiers

| Tier | Runtime | User experience | Main requirement |
| --- | --- | --- | --- |
| A | WebXR / Google Scene Viewer / Apple Quick Look | Markerless floor placement | ARCore-capable Android, or AR Quick Look on iOS |
| B | `<model-viewer>` | Touch-controlled 360-degree 3D viewer | Modern WebGL browser |
| C | Self-hosted AR.js 3.4.8 | Camera placement anchored to a printed Hiro marker | HTTPS, camera access, WebGL, printed marker |

The Android Scene Viewer intent targets the Google application package and
uses `mode=ar_preferred`. If native AR is unavailable, Scene Viewer can return
to a 3D view instead of requiring the ARCore package.

## Marker AR contract

- Route: `/ar/{model_id}/marker`
- Printable marker: `/ar/marker`
- The black outside square is `0.18 m` and must measure 18 cm after printing.
- Print on A4 at 100% scale. Disable `Fit to page` and browser print scaling.
- Put the sheet flat on the floor, with uniform light and the full black border
  visible to the camera.
- The GLB has already been calibrated by the backend in metres. The marker
  runtime never changes model scale; it translates only the model's
  bottom-centre pivot to the marker origin.
- A dimension mismatch above 5% is displayed as a QA warning instead of being
  silently corrected in the browser.

Marker tracking is a compatibility fallback, not a replacement for native
plane detection. It has no environment meshing or real-world occlusion, and
registration accuracy depends on print accuracy, camera calibration, lighting,
and marker visibility. It should be validated on the OAT device matrix before
claiming measurement-grade placement.

## Privacy and lifecycle

- Camera capture starts only after an explicit user action.
- Frames are processed locally in the browser and are not uploaded.
- Camera tracks, WebGL resources, model geometry, materials, and textures are
  explicitly disposed when the user leaves or retries the view.
- AR.js, its camera calibration file, and the Hiro marker are pinned and served
  from `/public/vendor/arjs`; the camera path has no runtime CDN dependency.

## Production requirements

1. Serve the frontend and model assets over trusted HTTPS.
2. Keep `Permissions-Policy: camera=(self)` for the frontend origin.
3. Allow same-origin access to `/vendor/arjs/*`.
4. Keep GLB URLs reachable by the mobile browser with correct CORS and
   `model/gltf-binary` MIME type.
5. Rebuild and recreate the frontend container after updating these files.

## OAT checks

Test at least one device from each group:

1. ARCore-supported Android: direct floor placement and fixed scale.
2. Android without ARCore: 360-degree view and marker camera flow.
3. iPhone/iPad: Quick Look using the calibrated USDZ.
4. Low-memory Android: model load, camera shutdown, rotation controls, and
   repeated enter/exit cycles without a growing memory footprint.

Measure the printed black square with a ruler, compare one known product edge
in the camera view, and record the observed error. Native and marker modes must
both retain the backend dimensions, but they have different tracking accuracy.
