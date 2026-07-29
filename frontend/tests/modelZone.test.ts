import { describe, expect, it } from "vitest";
import {
  BoxGeometry,
  Group,
  Mesh,
  MeshStandardMaterial
} from "three";
import {
  applyZoneColor,
  normalizeZoneNodeName,
  prepareZoneBindings
} from "@/lib/modelZones";

function mesh(name: string, color = "#ffffff"): Mesh {
  const value = new Mesh(
    new BoxGeometry(1, 1, 1),
    new MeshStandardMaterial({ color })
  );
  value.name = name;
  return value;
}

describe("ModelZone bindings", () => {
  it("normalizes exporter node names and binds aliases to canonical zones", () => {
    const scene = new Group();
    const bodyGroup = new Group();
    bodyGroup.name = "Sofa Body";
    bodyGroup.add(mesh("Upholstery"));
    const legsGroup = new Group();
    legsGroup.name = "zone-legs";
    legsGroup.add(mesh("leg_mesh"));
    scene.add(bodyGroup, legsGroup, mesh("decorative_trim"));

    const bindings = prepareZoneBindings(scene, ["zone_body", "zone_legs"]);

    expect(normalizeZoneNodeName(" Zone-Legs.001 ")).toBe("zone_legs_001");
    expect(bindings.get("zone_legs")).toHaveLength(1);
    // Body receives its named mesh and any otherwise-unassigned primary mesh.
    expect(bindings.get("zone_body")).toHaveLength(2);
  });

  it("updates a bound material color immediately", () => {
    const material = new MeshStandardMaterial({ color: "#ffffff" });

    applyZoneColor([material], "#3f6255");

    expect(material.color.getHexString()).toBe("3f6255");
    expect(material.version).toBeGreaterThan(0);
  });
});
