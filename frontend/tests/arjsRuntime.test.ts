import * as THREE from "three";
import { describe, expect, it } from "vitest";
import {
  groundAlignMetricModel,
  markerDimensionWarning
} from "@/lib/arjsRuntime";

describe("marker AR metric contracts", () => {
  it("moves a metric model to bottom-centre without changing its scale", () => {
    const model = new THREE.Group();
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.94, 1.28));
    mesh.position.set(4, 3, -2);
    model.add(mesh);

    const originalScale = model.scale.clone();
    const measured = groundAlignMetricModel(model);
    const aligned = new THREE.Box3().setFromObject(model);
    const center = aligned.getCenter(new THREE.Vector3());

    expect(measured.width_m).toBeCloseTo(2.2, 6);
    expect(measured.height_m).toBeCloseTo(0.94, 6);
    expect(measured.depth_m).toBeCloseTo(1.28, 6);
    expect(aligned.min.y).toBeCloseTo(0, 6);
    expect(center.x).toBeCloseTo(0, 6);
    expect(center.z).toBeCloseTo(0, 6);
    expect(model.scale).toEqual(originalScale);
  });

  it("accepts dimensions within five percent and warns above tolerance", () => {
    const expected = { width_m: 2.2, height_m: 0.94, depth_m: 1.28 };

    expect(
      markerDimensionWarning(
        { width_m: 2.21, height_m: 0.93, depth_m: 1.29 },
        expected
      )
    ).toBeNull();
    expect(
      markerDimensionWarning(
        { width_m: 2.5, height_m: 0.94, depth_m: 1.28 },
        expected
      )
    ).toContain("بیش از ۵٪");
  });
});
