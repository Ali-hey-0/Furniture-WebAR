"use client";

import { useConfiguratorStore } from "@/store/useConfiguratorStore";

export function StudioEnvironment() {
  const theme = useConfiguratorStore((state) => state.theme);
  const isDark = theme === "dark";
  const background = isDark ? "#151a19" : "#e8e3da";

  return (
    <>
      <color attach="background" args={[background]} />
      <fog attach="fog" args={[background, 8, 18]} />
      <ambientLight intensity={isDark ? 0.8 : 0.66} />
      <hemisphereLight
        color={isDark ? "#d9eee8" : "#fff7e8"}
        groundColor={isDark ? "#171f1c" : "#6c756d"}
        intensity={isDark ? 1.35 : 1.15}
      />
      <directionalLight
        position={[4.5, 7, 4]}
        intensity={isDark ? 2.8 : 2.4}
        color={isDark ? "#f4f2dc" : "#fff4de"}
      />
      <directionalLight
        position={[-4, 3, -2]}
        intensity={isDark ? 1.1 : 0.85}
        color={isDark ? "#9fc9c4" : "#d8e8ff"}
      />
      {/* Stable contact ellipse: avoids fragile mobile shadow-map shaders. */}
      <mesh
        rotation={[-Math.PI / 2, 0, 0]}
        position={[0, -0.008, 0]}
        scale={[2.2, 1.25, 1]}
        renderOrder={-1}
      >
        <circleGeometry args={[1, 64]} />
        <meshBasicMaterial
          transparent
          depthWrite={false}
          opacity={isDark ? 0.32 : 0.14}
          color={isDark ? "#050706" : "#3d342d"}
        />
      </mesh>
    </>
  );
}
