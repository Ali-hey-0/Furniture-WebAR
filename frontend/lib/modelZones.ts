import {
  Color,
  Material,
  Mesh,
  MeshStandardMaterial,
  Object3D
} from "three";

export type ZoneBindings = Map<string, MeshStandardMaterial[]>;

export function normalizeZoneNodeName(name: string): string {
  return name
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

function asStandardMaterial(material: Material): MeshStandardMaterial {
  if (material instanceof MeshStandardMaterial) {
    return material.clone();
  }

  const color =
    "color" in material && material.color instanceof Color
      ? material.color.clone()
      : new Color("#d7c7b5");
  return new MeshStandardMaterial({ color, roughness: 0.82, metalness: 0 });
}

function findZoneForMesh(
  mesh: Mesh,
  root: Object3D,
  normalizedZones: Map<string, string>
): string | null {
  let cursor: Object3D | null = mesh;
  while (cursor) {
    const normalizedNodeName = normalizeZoneNodeName(cursor.name);
    const exactMatch = normalizedZones.get(normalizedNodeName);
    const aliasMatch = [...normalizedZones.entries()].find(
      ([normalizedZone]) => {
        const shortName = normalizedZone.replace(/^zone_/, "");
        return (
          normalizedNodeName === shortName ||
          normalizedNodeName.startsWith(`${shortName}_`) ||
          normalizedNodeName.endsWith(`_${shortName}`) ||
          normalizedNodeName.includes(`_${shortName}_`)
        );
      }
    )?.[1];
    const match = exactMatch ?? aliasMatch;
    if (match) {
      return match;
    }
    if (cursor === root) {
      break;
    }
    cursor = cursor.parent;
  }
  return null;
}

export function prepareZoneBindings(
  scene: Object3D,
  zoneNames: string[]
): ZoneBindings {
  const bindings: ZoneBindings = new Map(
    zoneNames.map((zoneName) => [zoneName, []])
  );
  const normalizedZones = new Map(
    zoneNames.map((zoneName) => [normalizeZoneNodeName(zoneName), zoneName])
  );
  const unassigned: Mesh[] = [];

  scene.traverse((node) => {
    if (!(node instanceof Mesh)) {
      return;
    }

    // Imported meshes use the shader-free studio contact shadow. This avoids
    // driver-specific f_getShadow_float4 warnings on older mobile GPUs.
    node.castShadow = false;
    node.receiveShadow = false;
    // SkeletonUtils shares BufferGeometry references. Clone them so this
    // model can release its own GPU buffers without invalidating GLTF cache.
    node.geometry = node.geometry.clone();
    const sourceMaterials = Array.isArray(node.material)
      ? node.material
      : [node.material];
    const clonedMaterials = sourceMaterials.map(asStandardMaterial);
    node.material = Array.isArray(node.material)
      ? clonedMaterials
      : clonedMaterials[0]!;

    const zoneName = findZoneForMesh(node, scene, normalizedZones);
    if (zoneName) {
      bindings.get(zoneName)?.push(...clonedMaterials);
    } else {
      unassigned.push(node);
    }
  });

  const fallbackZone =
    bindings.has("zone_body") ? "zone_body" : (zoneNames[0] ?? null);
  const fallbackMaterials = fallbackZone
    ? bindings.get(fallbackZone)
    : undefined;
  if (fallbackMaterials) {
    for (const mesh of unassigned) {
      const materials = Array.isArray(mesh.material)
        ? mesh.material
        : [mesh.material];
      fallbackMaterials.push(
        ...materials.filter(
          (material): material is MeshStandardMaterial =>
            material instanceof MeshStandardMaterial
        )
      );
    }
  }

  return bindings;
}

export function applyZoneColor(
  materials: MeshStandardMaterial[],
  color: string
): void {
  for (const material of materials) {
    material.color.set(color);
    material.needsUpdate = true;
  }
}
