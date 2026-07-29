"use client";

import { useConfiguratorStore } from "@/store/useConfiguratorStore";

export function PerformanceOverlay() {
  const metrics = useConfiguratorStore((state) => state.rendererMetrics);
  const payloadSize = useConfiguratorStore(
    (state) => state.manifest?.payload_size_mb ?? 0
  );
  const budgetPercent = Math.min(100, (payloadSize / 5) * 100);

  return (
    <div className="performance-overlay" aria-label="عملکرد پردازشگر سه‌بعدی">
      <div>
        <span className={`status-dot status-dot--${metrics.contextState}`} />
        <strong>{metrics.fps || "—"}</strong>
        <small>FPS</small>
      </div>
      <div>
        <strong>{metrics.textures}</strong>
        <small>نقشه‌های GPU</small>
      </div>
      <div className="budget-meter">
        <span>
          حجم مدل
          <b>{payloadSize.toFixed(2)} / 5 MB</b>
        </span>
        <i>
          <em style={{ width: `${budgetPercent}%` }} />
        </i>
      </div>
    </div>
  );
}
