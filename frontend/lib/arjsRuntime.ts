import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { KTX2Loader } from "three/addons/loaders/KTX2Loader.js";
import { MeshoptDecoder } from "three/addons/libs/meshopt_decoder.module.js";
import {
  ARJS_CAMERA_PARAMETERS_URL,
  ARJS_HIRO_PATTERN_URL,
  ARJS_SCRIPT_URL,
  ARJS_VERSION,
  MARKER_SIZE_METRES
} from "@/lib/arConstants";
import type { ConfiguratorManifest, ModelDimensions } from "@/lib/types";

interface ARToolkitSource {
  ready: boolean;
  domElement: HTMLVideoElement | null;
  init(onReady: () => void, onError?: (error: unknown) => void): void;
  onResizeElement(): void;
  copyElementSizeTo(element: HTMLElement): void;
  dispose?: () => void;
}

interface ARToolkitContext {
  arController?: { canvas?: HTMLCanvasElement } | null;
  init(onReady: () => void): void;
  update(source: HTMLVideoElement): void;
  getProjectionMatrix(): THREE.Matrix4;
}

interface ARMarkerControls {
  dispose?: () => void;
}

interface THREExNamespace {
  ArToolkitSource: new (parameters: Record<string, unknown>) => ARToolkitSource;
  ArToolkitContext: new (
    parameters: Record<string, unknown>
  ) => ARToolkitContext;
  ArMarkerControls: new (
    context: ARToolkitContext,
    object: THREE.Object3D,
    parameters: Record<string, unknown>
  ) => ARMarkerControls;
}

interface ARJSWindow extends Window {
  THREE?: typeof THREE;
  THREEx?: THREExNamespace;
}

export interface MarkerARRuntimeOptions {
  container: HTMLElement;
  manifest: ConfiguratorManifest;
  onTrackingChange?: (tracking: boolean) => void;
  onScaleWarning?: (message: string | null) => void;
}

export interface MarkerARSession {
  rotateBy(radians: number): void;
  dispose(): void;
}

let runtimePromise: Promise<THREExNamespace> | null = null;

function loadScript(url: string): Promise<void> {
  const existing = document.querySelector<HTMLScriptElement>(
    `script[data-arjs-runtime="${ARJS_VERSION}"]`
  );
  if (existing?.dataset.loaded === "true") {
    return Promise.resolve();
  }

  return new Promise((resolve, reject) => {
    const script = existing ?? document.createElement("script");
    const handleLoad = () => {
      script.dataset.loaded = "true";
      resolve();
    };
    const handleError = () => {
      script.remove();
      reject(new Error("موتور تشخیص نشانگر بارگذاری نشد."));
    };
    script.addEventListener("load", handleLoad, { once: true });
    script.addEventListener("error", handleError, { once: true });
    if (!existing) {
      script.src = url;
      script.async = true;
      script.crossOrigin = "anonymous";
      script.dataset.arjsRuntime = ARJS_VERSION;
      document.head.appendChild(script);
    }
  });
}

export function loadARJSRuntime(): Promise<THREExNamespace> {
  const browserWindow = window as ARJSWindow;
  if (browserWindow.THREEx) {
    return Promise.resolve(browserWindow.THREEx);
  }
  if (runtimePromise) {
    return runtimePromise;
  }

  browserWindow.THREE = THREE;
  runtimePromise = loadScript(ARJS_SCRIPT_URL)
    .then(() => {
      if (!browserWindow.THREEx) {
        throw new Error("موتور نشانگر پس از بارگذاری آماده نشد.");
      }
      return browserWindow.THREEx;
    })
    .catch((error: unknown) => {
      runtimePromise = null;
      throw error;
    });
  return runtimePromise;
}

function disposeObject(root: THREE.Object3D): void {
  const textures = new Set<THREE.Texture>();
  const materials = new Set<THREE.Material>();
  const geometries = new Set<THREE.BufferGeometry>();
  root.traverse((node) => {
    if (!(node instanceof THREE.Mesh)) {
      return;
    }
    geometries.add(node.geometry);
    const nodeMaterials = Array.isArray(node.material)
      ? node.material
      : [node.material];
    for (const material of nodeMaterials) {
      materials.add(material);
      for (const value of Object.values(material)) {
        if (value instanceof THREE.Texture) {
          textures.add(value);
        }
      }
    }
  });
  textures.forEach((texture) => texture.dispose());
  materials.forEach((material) => material.dispose());
  geometries.forEach((geometry) => geometry.dispose());
}

export function markerDimensionWarning(
  measured: ModelDimensions,
  expected: ModelDimensions,
  tolerance = 0.05
): string | null {
  const variance = Math.max(
    Math.abs(measured.width_m - expected.width_m) / expected.width_m,
    Math.abs(measured.height_m - expected.height_m) / expected.height_m,
    Math.abs(measured.depth_m - expected.depth_m) / expected.depth_m
  );
  if (!Number.isFinite(variance) || variance <= tolerance) {
    return null;
  }
  return "ابعاد فایل GLB با ابعاد ثبت‌شده بیش از ۵٪ اختلاف دارد؛ مقیاس مدل تغییر داده نشد و باید در QA بررسی شود.";
}

export function groundAlignMetricModel(
  model: THREE.Object3D
): ModelDimensions {
  const bounds = new THREE.Box3().setFromObject(model);
  if (bounds.isEmpty()) {
    throw new Error("فایل سه‌بعدی فاقد هندسهٔ قابل‌نمایش است.");
  }
  const size = bounds.getSize(new THREE.Vector3());
  const center = bounds.getCenter(new THREE.Vector3());

  // The backend has already calibrated GLB units to metres. Moving the
  // bottom-centre to the marker origin is safe; changing scale here is not.
  model.position.add(new THREE.Vector3(-center.x, -bounds.min.y, -center.z));
  return {
    width_m: size.x,
    height_m: size.y,
    depth_m: size.z
  };
}

function cameraErrorMessage(error: unknown): string {
  const errorName =
    error instanceof DOMException || error instanceof Error
      ? error.name
      : typeof error === "object" && error !== null && "name" in error
      ? String(error.name)
      : "";
  if (errorName === "NotAllowedError" || errorName === "PermissionDeniedError") {
      return "دسترسی دوربین رد شد. اجازهٔ Camera را در تنظیمات مرورگر فعال کنید.";
  }
  if (errorName === "NotFoundError" || errorName === "DevicesNotFoundError") {
      return "دوربین پشتی قابل‌استفاده روی این دستگاه پیدا نشد.";
  }
  return error instanceof Error
    ? error.message
    : "دوربین برای حالت نشانگر آماده نشد.";
}

export async function startMarkerARSession({
  container,
  manifest,
  onTrackingChange,
  onScaleWarning
}: MarkerARRuntimeOptions): Promise<MarkerARSession> {
  if (!window.isSecureContext && window.location.hostname !== "localhost") {
    throw new Error("حالت دوربین فقط روی دامنهٔ HTTPS اجرا می‌شود.");
  }
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new Error("مرورگر این دستگاه دسترسی استاندارد دوربین را ندارد.");
  }

  const THREEx = await loadARJSRuntime();
  const scene = new THREE.Scene();
  const camera = new THREE.Camera();
  camera.matrixAutoUpdate = false;
  scene.add(camera);

  const renderer = new THREE.WebGLRenderer({
    alpha: true,
    antialias: true,
    powerPreference: "high-performance"
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1;
  renderer.setClearColor(0x000000, 0);
  renderer.domElement.setAttribute("aria-label", "نمای دوربین واقعیت افزوده");
  renderer.domElement.style.position = "absolute";
  renderer.domElement.style.inset = "0";
  renderer.domElement.style.zIndex = "1";
  container.appendChild(renderer.domElement);
  const ktx2Loader = new KTX2Loader()
    .setTranscoderPath("/basis/")
    .detectSupport(renderer);

  scene.add(new THREE.HemisphereLight(0xffffff, 0x404840, 2.1));
  const keyLight = new THREE.DirectionalLight(0xffffff, 2.4);
  keyLight.position.set(2.5, 4, 2.5);
  scene.add(keyLight);

  const markerRoot = new THREE.Group();
  markerRoot.visible = false;
  scene.add(markerRoot);
  const modelPivot = new THREE.Group();
  markerRoot.add(modelPivot);

  const source = new THREEx.ArToolkitSource({
    sourceType: "webcam",
    sourceWidth: 1280,
    sourceHeight: 720,
    displayWidth: window.innerWidth,
    displayHeight: window.innerHeight
  });
  const context = new THREEx.ArToolkitContext({
    cameraParametersUrl: ARJS_CAMERA_PARAMETERS_URL,
    detectionMode: "mono",
    canvasWidth: 640,
    canvasHeight: 480,
    maxDetectionRate: 30
  });
  const controls = new THREEx.ArMarkerControls(context, markerRoot, {
    type: "pattern",
    patternUrl: ARJS_HIRO_PATTERN_URL,
    size: MARKER_SIZE_METRES,
    changeMatrixMode: "modelViewMatrix",
    smooth: true,
    smoothCount: 5,
    smoothTolerance: 0.01,
    smoothThreshold: 2
  });

  let frameId = 0;
  let disposed = false;
  let tracking = false;
  let loadedModel: THREE.Object3D | null = null;

  const resize = () => {
    if (!source.ready || !source.domElement) {
      return;
    }
    source.onResizeElement();
    source.copyElementSizeTo(renderer.domElement);
    const controllerCanvas = context.arController?.canvas;
    if (controllerCanvas) {
      source.copyElementSizeTo(controllerCanvas);
    }
  };

  const cleanup = () => {
    if (disposed) {
      return;
    }
    disposed = true;
    window.cancelAnimationFrame(frameId);
    window.removeEventListener("resize", resize);
    controls.dispose?.();
    const video = source.domElement;
    if (video?.srcObject instanceof MediaStream) {
      video.srcObject.getTracks().forEach((track) => track.stop());
      video.srcObject = null;
    }
    source.dispose?.();
    video?.remove();
    if (loadedModel) {
      disposeObject(loadedModel);
    }
    renderer.dispose();
    renderer.forceContextLoss();
    ktx2Loader.dispose();
    renderer.domElement.remove();
  };

  try {
    const sourceReady = new Promise<void>((resolve, reject) => {
      source.init(resolve, (error) =>
        reject(new Error(cameraErrorMessage(error)))
      );
    });
    const contextReady = new Promise<void>((resolve) => {
      context.init(() => {
        camera.projectionMatrix.copy(context.getProjectionMatrix());
        resolve();
      });
    });
    const loader = new GLTFLoader();
    loader.setCrossOrigin("anonymous");
    loader.setMeshoptDecoder(MeshoptDecoder);
    loader.setKTX2Loader(ktx2Loader);
    const modelReady = loader.loadAsync(manifest.geometry_url);

    const [gltf] = await Promise.all([modelReady, sourceReady, contextReady]);
    if (disposed || !source.domElement) {
      throw new Error("راه‌اندازی حالت نشانگر لغو شد.");
    }

    source.domElement.classList.add("arjs-camera-feed");
    source.domElement.style.position = "absolute";
    source.domElement.style.inset = "0";
    source.domElement.style.zIndex = "0";
    source.domElement.style.objectFit = "cover";
    source.domElement.style.maxWidth = "none";
    container.prepend(source.domElement);

    loadedModel = gltf.scene;
    const measured = groundAlignMetricModel(loadedModel);
    onScaleWarning?.(
      markerDimensionWarning(measured, manifest.dimensions)
    );
    modelPivot.add(loadedModel);
    window.addEventListener("resize", resize, { passive: true });
    resize();

    const render = () => {
      if (disposed) {
        return;
      }
      frameId = window.requestAnimationFrame(render);
      if (source.ready && source.domElement) {
        context.update(source.domElement);
      }
      if (tracking !== markerRoot.visible) {
        tracking = markerRoot.visible;
        onTrackingChange?.(tracking);
      }
      renderer.render(scene, camera);
    };
    render();
  } catch (error) {
    cleanup();
    throw error;
  }

  return {
    rotateBy(radians: number) {
      modelPivot.rotation.y += radians;
    },
    dispose: cleanup
  };
}
