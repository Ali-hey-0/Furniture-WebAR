import { describe, expect, it } from "vitest";
import {
  ManifestValidationError,
  parseManifest
} from "@/lib/manifestParser";

function validManifest() {
  return {
    model_id: "sofa-atlas_01",
    geometry_url: "https://cdn.example.com/models/atlas.glb#ignored",
    dimensions: {
      width_m: 2.2,
      height_m: 0.86,
      depth_m: 0.94
    },
    zones: {
      zone_body: {
        albedo_url: "https://cdn.example.com/maps/body-albedo.ktx2",
        normal_url: "https://cdn.example.com/maps/body-normal.ktx2",
        orm_url: "https://cdn.example.com/maps/body-orm.ktx2"
      },
      zone_legs: {
        albedo_url: "/materials/walnut/albedo.svg",
        normal_url: "/materials/common/normal.svg",
        orm_url: "/materials/walnut/orm.svg"
      }
    },
    payload_size_mb: 4.72,
    qa_passed: true
  };
}

describe("parseManifest", () => {
  it("returns a normalized, immutable manifest", () => {
    const parsed = parseManifest(validManifest());

    expect(parsed.model_id).toBe("sofa-atlas_01");
    expect(parsed.geometry_url).toBe(
      "https://cdn.example.com/models/atlas.glb"
    );
    expect(parsed.zones.zone_legs?.albedo_url).toBe(
      "/materials/walnut/albedo.svg"
    );
    expect(Object.isFrozen(parsed)).toBe(true);
    expect(Object.isFrozen(parsed.zones)).toBe(true);
  });

  it("accepts and sanitizes an optional USDZ Quick Look URL", () => {
    const raw = {
      ...validManifest(),
      usdz_url: "https://cdn.example.com/models/atlas.usdz#preview"
    };

    expect(parseManifest(raw).usdz_url).toBe(
      "https://cdn.example.com/models/atlas.usdz"
    );
  });

  it("validates metric dimensions and geometry provenance", () => {
    const parsed = parseManifest({
      ...validManifest(),
      geometry_provenance: {
        provider: "stable-fast-3d",
        fallback_used: false,
        source_count: 3,
        provider_errors: [],
        metric_scale_source: "a4_floor_marker",
        uniform_scale_factor: 1.125
      }
    });

    expect(parsed.dimensions).toEqual({
      width_m: 2.2,
      height_m: 0.86,
      depth_m: 0.94
    });
    expect(parsed.geometry_provenance?.provider).toBe("stable-fast-3d");
    expect(parsed.geometry_provenance?.metric_scale_source).toBe(
      "a4_floor_marker"
    );
    expect(parsed.geometry_provenance?.uniform_scale_factor).toBe(1.125);
  });

  it("accepts nullable scale provenance from the backend contract", () => {
    const parsed = parseManifest({
      ...validManifest(),
      geometry_provenance: {
        provider: "mock",
        fallback_used: true,
        source_count: 1,
        provider_errors: ["provider output rejected by QA"],
        metric_scale_source: null,
        uniform_scale_factor: null
      }
    });

    expect(parsed.geometry_provenance).toEqual({
      provider: "mock",
      fallback_used: true,
      source_count: 1,
      provider_errors: ["provider output rejected by QA"]
    });
  });

  it("parses operator scale QA metadata and warning status", () => {
    const parsed = parseManifest({
      ...validManifest(),
      qa_status: "scale_warning",
      scale_qa: {
        tolerance_ratio: 0.05,
        within_tolerance: false,
        expected_dimensions: {
          width_m: 2.2,
          height_m: 0.94,
          depth_m: 1.28
        },
        measured_dimensions: {
          width_m: 2.2,
          height_m: 1.02,
          depth_m: 1.28
        },
        variance_ratios: {
          width_ratio: 0,
          height_ratio: 0.0851,
          depth_ratio: 0
        },
        ground_axis: "Y",
        ground_offset_m: 0,
        axis_scale_factors: [1, 0.734375, 1.361702]
      }
    });

    expect(parsed.qa_status).toBe("scale_warning");
    expect(parsed.scale_qa?.within_tolerance).toBe(false);
    expect(parsed.scale_qa?.expected_dimensions.height_m).toBe(0.94);
  });

  it.each([
    ["missing zones", { ...validManifest(), zones: {} }, "manifest.zones"],
    [
      "missing body zone",
      {
        ...validManifest(),
        zones: { zone_legs: validManifest().zones.zone_legs }
      },
      "manifest.zones.zone_body"
    ],
    [
      "oversized payload",
      { ...validManifest(), payload_size_mb: 5.01 },
      "manifest.payload_size_mb"
    ],
    [
      "invalid QA type",
      { ...validManifest(), qa_passed: "yes" },
      "manifest.qa_passed"
    ],
    [
      "invalid metric dimensions",
      {
        ...validManifest(),
        dimensions: { width_m: 0, height_m: 0.86, depth_m: 0.94 }
      },
      "manifest.dimensions.width_m"
    ],
    [
      "unsafe geometry protocol",
      { ...validManifest(), geometry_url: "javascript:alert(1)" },
      "manifest.geometry_url"
    ],
    [
      "embedded credentials",
      {
        ...validManifest(),
        geometry_url: "https://admin:secret@cdn.example.com/asset.glb"
      },
      "manifest.geometry_url"
    ]
  ])("rejects %s with a field-specific error", (_, raw, path) => {
    expect(() => parseManifest(raw)).toThrow(ManifestValidationError);
    expect(() => parseManifest(raw)).toThrow(path);
  });

  it("rejects invalid zone names", () => {
    const raw = validManifest();
    raw.zones = {
      ...raw.zones,
      "Zone Body": raw.zones.zone_body
    } as typeof raw.zones;

    expect(() => parseManifest(raw)).toThrow(
      "zone names must match zone_<lowercase-name>"
    );
  });

  it("rejects unsupported root fields", () => {
    expect(() =>
      parseManifest({ ...validManifest(), admin: true })
    ).toThrow('contains unsupported field "admin"');
  });
});
