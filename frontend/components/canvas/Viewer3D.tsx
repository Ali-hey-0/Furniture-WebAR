"use client";

import {
  Component,
  Suspense,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ErrorInfo,
  type RefObject,
  type ReactNode
} from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { OrbitControls } from "@react-three/drei/core/OrbitControls.js";
import {
  ACESFilmicToneMapping,
  Box3,
  Group,
  PerspectiveCamera,
  Sphere,
  SRGBColorSpace,
  Vector3
} from "three";
import type { OrbitControls as OrbitControlsImpl } from "three-stdlib";
import { ModelZone } from "@/components/canvas/ModelZone";
import { StudioEnvironment } from "@/components/canvas/StudioEnvironment";
import { LoadingOverlay } from "@/components/ui/LoadingOverlay";
import { PerformanceOverlay } from "@/components/ui/PerformanceOverlay";
import type { ConfiguratorManifest } from "@/lib/types";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

interface Viewer3DProps {
  manifest: ConfiguratorManifest | null;
  autoRotate?: boolean;
}

interface ViewerErrorBoundaryProps {
  children: ReactNode;
  onError: (message: string) => void;
}

interface ViewerErrorBoundaryState {
  error: string | null;
}

class ViewerErrorBoundary extends Component<
  ViewerErrorBoundaryProps,
  ViewerErrorBoundaryState
> {
  state: ViewerErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ViewerErrorBoundaryState {
    return { error: error.message };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("3D viewer render failed", { error, componentStack: info.componentStack });
    this.props.onError(error.message);
  }

  render() {
    if (this.state.error) {
      return null;
    }
    return this.props.children;
  }
}

export function computeCameraFitDistance(
  radius: number,
  verticalFovRadians: number,
  aspect: number,
  margin = 1.28
): number {
  if (
    !Number.isFinite(radius) ||
    radius <= 0 ||
    !Number.isFinite(verticalFovRadians) ||
    verticalFovRadians <= 0 ||
    !Number.isFinite(aspect) ||
    aspect <= 0
  ) {
    return 4;
  }
  const horizontalFov =
    2 * Math.atan(Math.tan(verticalFovRadians / 2) * aspect);
  const limitingHalfFov = Math.max(
    0.01,
    Math.min(verticalFovRadians, horizontalFov) / 2
  );
  return (radius / Math.sin(limitingHalfFov)) * margin;
}

function AutoFrame({
  children,
  controlsRef,
  frameKey
}: {
  children: ReactNode;
  controlsRef: RefObject<OrbitControlsImpl | null>;
  frameKey: string;
}) {
  const groupRef = useRef<Group>(null);
  const camera = useThree((state) => state.camera);
  const invalidate = useThree((state) => state.invalidate);
  const viewportWidth = useThree((state) => state.size.width);
  const viewportHeight = useThree((state) => state.size.height);
  const frameRequestedRef = useRef(true);

  useEffect(() => {
    frameRequestedRef.current = true;
  }, [camera, frameKey, viewportHeight, viewportWidth]);

  useFrame(() => {
    if (!frameRequestedRef.current) {
      return;
    }
    const group = groupRef.current;
    if (!(group instanceof Group) || !(camera instanceof PerspectiveCamera)) {
      return;
    }
    const controls = controlsRef.current;
    if (!controls) {
      return;
    }

    group.position.set(0, 0, 0);
    group.updateWorldMatrix(true, true);
    const bounds = new Box3().setFromObject(group);
    if (bounds.isEmpty()) {
      return;
    }

    const center = bounds.getCenter(new Vector3());
    const dimensions = bounds.getSize(new Vector3());
    const sphere = bounds.getBoundingSphere(new Sphere());
    group.position.set(-center.x, -bounds.min.y, -center.z);
    group.updateWorldMatrix(true, true);

    const target = new Vector3(0, dimensions.y / 2, 0);
    const verticalFov = (camera.fov * Math.PI) / 180;
    const distance = computeCameraFitDistance(
      Math.max(sphere.radius, dimensions.length() / 2),
      verticalFov,
      camera.aspect
    );
    const previousTarget = controls.target;
    const direction = camera.position.clone().sub(previousTarget).normalize();
    if (direction.lengthSq() < 0.001) {
      direction.set(1, 0.58, 1).normalize();
    }

    camera.position.copy(target).addScaledVector(direction, distance);
    camera.near = Math.max(0.01, distance / 100);
    camera.far = Math.max(100, distance * 20);
    camera.lookAt(target);
    camera.updateProjectionMatrix();
    controls.target.copy(target);
    controls.minDistance = Math.max(0.35, sphere.radius * 0.7);
    controls.maxDistance = Math.max(8, sphere.radius * 8);
    controls.update();
    frameRequestedRef.current = false;
    invalidate();
  });

  return <group ref={groupRef}>{children}</group>;
}

function ProceduralPreview() {
  return (
    <group position={[0, -0.35, 0]} rotation={[0, -0.35, 0]}>
      <mesh castShadow receiveShadow position={[0, 0.32, 0]}>
        <boxGeometry args={[2.65, 0.48, 1.35]} />
        <meshStandardMaterial color="#bf7655" roughness={0.72} />
      </mesh>
      <mesh castShadow receiveShadow position={[0, 1.02, 0.5]}>
        <boxGeometry args={[2.65, 1.05, 0.34]} />
        <meshStandardMaterial color="#c98564" roughness={0.76} />
      </mesh>
      <mesh castShadow receiveShadow position={[-1.2, 0.72, 0]}>
        <boxGeometry args={[0.28, 0.82, 1.4]} />
        <meshStandardMaterial color="#b96e50" roughness={0.74} />
      </mesh>
      <mesh castShadow receiveShadow position={[1.2, 0.72, 0]}>
        <boxGeometry args={[0.28, 0.82, 1.4]} />
        <meshStandardMaterial color="#b96e50" roughness={0.74} />
      </mesh>
      {[
        [-1.05, -0.15, -0.45],
        [1.05, -0.15, -0.45],
        [-1.05, -0.15, 0.45],
        [1.05, -0.15, 0.45]
      ].map((position, index) => (
        <mesh
          key={index}
          castShadow
          position={position as [number, number, number]}
        >
          <cylinderGeometry args={[0.08, 0.1, 0.55, 12]} />
          <meshStandardMaterial color="#332923" roughness={0.48} metalness={0.08} />
        </mesh>
      ))}
    </group>
  );
}

function ContextLifecycle() {
  const gl = useThree((state) => state.gl);
  const invalidate = useThree((state) => state.invalidate);
  const setRendererMetrics = useConfiguratorStore(
    (state) => state.setRendererMetrics
  );
  const setLoadingState = useConfiguratorStore(
    (state) => state.setLoadingState
  );

  useEffect(() => {
    const canvas = gl.domElement;
    const handleLost = (event: Event) => {
      event.preventDefault();
      setRendererMetrics({ contextState: "lost" });
      setLoadingState(true, "در حال بازیابی نمایشگر", 45);
    };
    const handleRestored = () => {
      gl.resetState();
      setRendererMetrics({ contextState: "ready" });
      setLoadingState(false, "آماده", 100);
      invalidate();
    };

    canvas.addEventListener("webglcontextlost", handleLost, false);
    canvas.addEventListener("webglcontextrestored", handleRestored, false);
    return () => {
      canvas.removeEventListener("webglcontextlost", handleLost, false);
      canvas.removeEventListener("webglcontextrestored", handleRestored, false);
    };
  }, [gl, invalidate, setLoadingState, setRendererMetrics]);

  return null;
}

function PerformanceProbe() {
  const frameCount = useRef(0);
  const lastSample = useRef(0);
  const setRendererMetrics = useConfiguratorStore(
    (state) => state.setRendererMetrics
  );

  useFrame(({ clock, gl }) => {
    frameCount.current += 1;
    const now = clock.elapsedTime;
    const elapsed = now - lastSample.current;
    if (elapsed < 0.75) {
      return;
    }

    setRendererMetrics({
      fps: Math.round(frameCount.current / elapsed),
      geometries: gl.info.memory.geometries,
      textures: gl.info.memory.textures
    });
    frameCount.current = 0;
    lastSample.current = now;
  });
  return null;
}

export function Viewer3D({ manifest, autoRotate = false }: Viewer3DProps) {
  const [viewerError, setViewerError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const controlsRef = useRef<OrbitControlsImpl>(null);
  const handleError = useCallback((message: string) => {
    setViewerError(message);
  }, []);

  useEffect(() => {
    setViewerError(null);
    setLoadAttempt(0);
  }, [manifest?.geometry_url, manifest?.model_id]);

  useEffect(() => {
    if (!viewerError || !manifest || loadAttempt >= 3) {
      return;
    }
    const timeoutId = window.setTimeout(() => {
      setViewerError(null);
      setLoadAttempt((attempt) => attempt + 1);
    }, 750 * 2 ** loadAttempt);
    return () => window.clearTimeout(timeoutId);
  }, [loadAttempt, manifest, viewerError]);

  return (
    <section className="viewer-shell" aria-label="نمایشگر سه‌بعدی تعاملی مبلمان">
      <Canvas
        shadows={false}
        dpr={[1, 1.75]}
        camera={{ position: [3.8, 2.5, 4.8], fov: 36, near: 0.1, far: 100 }}
        gl={{
          antialias: true,
          alpha: false,
          powerPreference: "high-performance",
          preserveDrawingBuffer: false
        }}
        onCreated={({ gl }) => {
          gl.toneMapping = ACESFilmicToneMapping;
          gl.outputColorSpace = SRGBColorSpace;
          gl.shadowMap.enabled = false;
        }}
        fallback={
          <div className="viewer-fallback">
            WebGL روی این دستگاه در دسترس نیست.
          </div>
        }
      >
        <StudioEnvironment />
        <ContextLifecycle />
        <PerformanceProbe />
        <Suspense fallback={null}>
          <ViewerErrorBoundary
            key={
              manifest
                ? `${manifest.model_id}:${manifest.geometry_url}:${loadAttempt}`
                : "preview"
            }
            onError={handleError}
          >
            <AutoFrame
              controlsRef={controlsRef}
              frameKey={
                manifest
                  ? `${manifest.model_id}:${manifest.geometry_url}`
                  : "preview"
              }
            >
              {manifest ? (
                <ModelZone
                  manifest={manifest}
                  onError={handleError}
                  loadAttempt={loadAttempt}
                />
              ) : (
                <ProceduralPreview />
              )}
            </AutoFrame>
          </ViewerErrorBoundary>
        </Suspense>
        <OrbitControls
          ref={controlsRef}
          makeDefault
          enableDamping
          dampingFactor={0.075}
          minPolarAngle={Math.PI * 0.16}
          maxPolarAngle={Math.PI * 0.49}
          autoRotate={autoRotate}
          autoRotateSpeed={0.62}
        />
      </Canvas>
      {viewerError ? (
        <div className="viewer-error" role="alert">
          <span>نمایشگر متوقف شد</span>
          {viewerError}
        </div>
      ) : null}
      <div className="viewer-hint" aria-hidden="true">
        <span className="mouse-glyph" />
        برای چرخش بکشید · برای بزرگ‌نمایی پیمایش کنید
      </div>
      <PerformanceOverlay />
      <LoadingOverlay />
    </section>
  );
}
