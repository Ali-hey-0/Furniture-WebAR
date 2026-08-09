"use client";

import { useEffect, useMemo, useRef } from "react";
import { useThree } from "@react-three/fiber";
import { useGLTF } from "@react-three/drei/core/Gltf.js";
import { Mesh, MeshStandardMaterial, Object3D, Texture } from "three";
import { clone as cloneSkeleton } from "three/addons/utils/SkeletonUtils.js";
import { applyZoneColor, prepareZoneBindings } from "@/lib/modelZones";
import { smartTextureLoader } from "@/lib/textureLoader";
import type {
  ConfiguratorManifest,
  MaterialMaps,
  TextureSemantic
} from "@/lib/types";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

interface ModelZoneProps {
  manifest: ConfiguratorManifest;
  onError?: (message: string) => void;
  loadAttempt?: number;
}

interface LoadedMaps {
  albedo: Texture;
  normal: Texture;
  orm: Texture;
}

interface ActiveMaterial {
  maps: MaterialMaps;
  textures: LoadedMaps;
}

function sameMaps(left: MaterialMaps, right: MaterialMaps): boolean {
  return (
    left.albedo_url === right.albedo_url &&
    left.normal_url === right.normal_url &&
    left.orm_url === right.orm_url
  );
}

function releaseMaterialMaps(maps: MaterialMaps): void {
  smartTextureLoader.release(maps.albedo_url, "albedo");
  smartTextureLoader.release(maps.normal_url, "normal");
  smartTextureLoader.release(maps.orm_url, "orm");
}

async function acquireMaps(maps: MaterialMaps): Promise<LoadedMaps> {
  const requests: Array<[TextureSemantic, string]> = [
    ["albedo", maps.albedo_url],
    ["normal", maps.normal_url],
    ["orm", maps.orm_url]
  ];
  const results = await Promise.allSettled(
    requests.map(([semantic, url]) => smartTextureLoader.acquire(url, semantic))
  );
  const failed = results.find(
    (result): result is PromiseRejectedResult => result.status === "rejected"
  );
  if (failed) {
    results.forEach((result, index) => {
      if (result.status === "fulfilled") {
        const request = requests[index];
        if (request) {
          smartTextureLoader.release(request[1], request[0]);
        }
      }
    });
    throw failed.reason;
  }

  return {
    albedo: (results[0] as PromiseFulfilledResult<Texture>).value,
    normal: (results[1] as PromiseFulfilledResult<Texture>).value,
    orm: (results[2] as PromiseFulfilledResult<Texture>).value
  };
}

function applyMaps(
  materials: MeshStandardMaterial[],
  textures: LoadedMaps
): void {
  // Texture.channel selects the UV set, while MeshStandardMaterial itself
  // samples AO/roughness/metalness from the ORM R/G/B components.
  textures.orm.channel = 0;
  for (const material of materials) {
    material.map = textures.albedo;
    material.normalMap = textures.normal;
    material.aoMap = textures.orm;
    material.roughnessMap = textures.orm;
    material.metalnessMap = textures.orm;
    material.aoMapIntensity = 1;
    material.roughness = 1;
    material.metalness = 1;
    material.needsUpdate = true;
  }
}

function modelUrlForAttempt(url: string, attempt: number): string {
  if (attempt <= 0) {
    return url;
  }
  const parsed = new URL(url, window.location.href);
  parsed.searchParams.set("ar_retry", String(attempt));
  return parsed.toString();
}

export function ModelZone({
  manifest,
  onError,
  loadAttempt = 0
}: ModelZoneProps) {
  const gltf = useGLTF(
    modelUrlForAttempt(manifest.geometry_url, loadAttempt)
  );
  const gl = useThree((state) => state.gl);
  const invalidate = useThree((state) => state.invalidate);
  const zoneMaterials = useConfiguratorStore((state) => state.zoneMaterials);
  const zoneColors = useConfiguratorStore((state) => state.zoneColors);
  const setLoadingState = useConfiguratorStore(
    (state) => state.setLoadingState
  );
  const activeMaterialsRef = useRef<Map<string, ActiveMaterial>>(new Map());
  const pendingCountRef = useRef(0);

  smartTextureLoader.configureRenderer(gl);

  const scene = useMemo(
    () => cloneSkeleton(gltf.scene) as Object3D,
    [gltf.scene]
  );
  const zoneKey = Object.keys(manifest.zones).sort().join("|");
  const bindings = useMemo(
    () => prepareZoneBindings(scene, zoneKey.split("|").filter(Boolean)),
    [scene, zoneKey]
  );

  useEffect(() => {
    let cancelled = false;

    for (const [zoneName, maps] of Object.entries(zoneMaterials)) {
      const materials = bindings.get(zoneName);
      const current = activeMaterialsRef.current.get(zoneName);
      if (!materials?.length || (current && sameMaps(current.maps, maps))) {
        continue;
      }

      pendingCountRef.current += 1;
      setLoadingState(true, "در حال اعمال متریال", 68);
      void acquireMaps(maps)
        .then((textures) => {
          if (cancelled) {
            releaseMaterialMaps(maps);
            return;
          }

          applyMaps(materials, textures);
          const previous = activeMaterialsRef.current.get(zoneName);
          activeMaterialsRef.current.set(zoneName, { maps, textures });
          if (previous) {
            releaseMaterialMaps(previous.maps);
          }
        })
        .catch((error: unknown) => {
          if (!cancelled) {
            const message =
              error instanceof Error
                ? error.message
                : "تغییر متریال انجام نشد.";
            onError?.(message);
          }
        })
        .finally(() => {
          pendingCountRef.current = Math.max(0, pendingCountRef.current - 1);
          if (pendingCountRef.current === 0 && !cancelled) {
            setLoadingState(false, "آماده", 100);
          }
        });
    }

    return () => {
      cancelled = true;
    };
  }, [bindings, onError, setLoadingState, zoneMaterials]);

  useEffect(() => {
    for (const [zoneName, color] of Object.entries(zoneColors)) {
      const materials = bindings.get(zoneName);
      if (materials?.length) {
        applyZoneColor(materials, color);
      }
    }
    invalidate();
  }, [bindings, invalidate, zoneColors]);

  useEffect(
    () => () => {
      for (const active of activeMaterialsRef.current.values()) {
        releaseMaterialMaps(active.maps);
      }
      activeMaterialsRef.current.clear();

      const disposed = new Set<MeshStandardMaterial>();
      const disposedGeometry = new Set<string>();
      scene.traverse((node) => {
        if (node instanceof Mesh) {
          if (!disposedGeometry.has(node.geometry.uuid)) {
            node.geometry.dispose();
            disposedGeometry.add(node.geometry.uuid);
          }
          const materials = Array.isArray(node.material)
            ? node.material
            : [node.material];
          for (const material of materials) {
            if (
              material instanceof MeshStandardMaterial &&
              !disposed.has(material)
            ) {
              material.dispose();
              disposed.add(material);
            }
          }
        }
      });
    },
    [scene]
  );

  return <primitive object={scene} dispose={null} />;
}
