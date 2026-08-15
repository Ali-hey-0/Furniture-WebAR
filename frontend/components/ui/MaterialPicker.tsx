"use client";

import type { MaterialPreset } from "@/lib/types";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

const PRESETS: Array<MaterialPreset & { color: string }> = [
  {
    id: "terracotta",
    label: "سفالی",
    color: "#c27b5d",
    swatch: "linear-gradient(135deg, #ca8365, #92513f)",
    maps: {
      albedo_url: "/materials/terracotta/albedo.png",
      normal_url: "/materials/common/normal.png",
      orm_url: "/materials/terracotta/orm.png"
    }
  },
  {
    id: "oat",
    label: "کرم طبیعی",
    color: "#d6c7b0",
    swatch: "linear-gradient(135deg, #d9cbb7, #a99a85)",
    maps: {
      albedo_url: "/materials/oat/albedo.png",
      normal_url: "/materials/common/normal.png",
      orm_url: "/materials/oat/orm.png"
    }
  },
  {
    id: "forest",
    label: "سبز جنگلی",
    color: "#526e60",
    swatch: "linear-gradient(135deg, #587264, #293f37)",
    maps: {
      albedo_url: "/materials/forest/albedo.png",
      normal_url: "/materials/common/normal.png",
      orm_url: "/materials/forest/orm.png"
    }
  },
  {
    id: "walnut",
    label: "گردویی",
    color: "#704a35",
    swatch: "linear-gradient(135deg, #79523e, #33251f)",
    maps: {
      albedo_url: "/materials/walnut/albedo.png",
      normal_url: "/materials/common/normal.png",
      orm_url: "/materials/walnut/orm.png"
    }
  }
];

function displayZoneName(zoneName: string): string {
  const labels: Record<string, string> = {
    zone_body: "بدنه",
    zone_cushion: "کوسن",
    zone_legs: "پایه‌ها"
  };
  return labels[zoneName] ?? zoneName.replace(/^zone_/, "").replaceAll("_", " ");
}

export function MaterialPicker() {
  const manifest = useConfiguratorStore((state) => state.manifest);
  const activeZone = useConfiguratorStore((state) => state.activeZone);
  const zoneMaterials = useConfiguratorStore((state) => state.zoneMaterials);
  const zoneColors = useConfiguratorStore((state) => state.zoneColors);
  const setActiveZone = useConfiguratorStore((state) => state.setActiveZone);
  const swapZoneMaterial = useConfiguratorStore(
    (state) => state.swapZoneMaterial
  );
  const setZoneColor = useConfiguratorStore((state) => state.setZoneColor);
  const zoneNames = Object.keys(manifest?.zones ?? {});

  if (zoneNames.length === 0) {
    return (
      <aside className="material-panel material-panel--empty">
        <p className="eyebrow">کتابخانه متریال</p>
        <h2>آماده برای مدل شما</h2>
        <p>
          تصویر محصول را بارگذاری یا مانیفست معتبر را وارد کنید تا متریال هر
          بخش را جداگانه تغییر دهید.
        </p>
      </aside>
    );
  }

  return (
    <aside className="material-panel" aria-label="تنظیم متریال">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">کتابخانه متریال</p>
          <h2>انتخاب پوشش</h2>
        </div>
        <span className="live-pill">
          <i />
          زنده
        </span>
      </div>

      <div className="zone-tabs" role="tablist" aria-label="بخش‌های مبلمان">
        {zoneNames.map((zoneName) => (
          <button
            key={zoneName}
            type="button"
            role="tab"
            aria-selected={zoneName === activeZone}
            className={zoneName === activeZone ? "is-active" : ""}
            onClick={() => setActiveZone(zoneName)}
          >
            {displayZoneName(zoneName)}
          </button>
        ))}
      </div>

      <div className="swatch-grid">
        {PRESETS.map((preset) => {
          const isSelected =
            zoneMaterials[activeZone]?.albedo_url === preset.maps.albedo_url;
          return (
            <button
              key={preset.id}
              type="button"
              className={`swatch-option${isSelected ? " is-selected" : ""}`}
              aria-pressed={isSelected}
              aria-label={`اعمال ${preset.label} روی ${displayZoneName(activeZone)}`}
              onClick={() => {
                swapZoneMaterial(activeZone, preset.maps);
                setZoneColor(activeZone, "#ffffff");
              }}
            >
              <span
                className="swatch-chip"
                style={{ background: preset.swatch }}
              />
              <span>{preset.label}</span>
              <i aria-hidden="true">✓</i>
            </button>
          );
        })}
      </div>

      <div className="color-control">
        <div>
          <label htmlFor="zone-color">رنگ دلخواه این بخش</label>
          <small>رنگ بدون بازسازی مدل، همان لحظه اعمال می‌شود.</small>
        </div>
        <input
          id="zone-color"
          type="color"
          value={zoneColors[activeZone] ?? "#ffffff"}
          onChange={(event) => setZoneColor(activeZone, event.target.value)}
          aria-label={`انتخاب رنگ ${displayZoneName(activeZone)}`}
          suppressHydrationWarning
        />
      </div>

      <p className="panel-footnote">
        نقشه‌ها روی دستگاه ذخیره می‌شوند و انتخاب دوباره بدون درخواست شبکه
        اعمال خواهد شد.
      </p>
    </aside>
  );
}
