"use client";

import { useProgress } from "@react-three/drei/core/Progress.js";
import { useConfiguratorStore } from "@/store/useConfiguratorStore";

export function LoadingOverlay() {
  const { active, progress, item } = useProgress();
  const isLoading = useConfiguratorStore((state) => state.isLoading);
  const loadingMessage = useConfiguratorStore((state) => state.loadingMessage);
  const loadingProgress = useConfiguratorStore(
    (state) => state.loadingProgress
  );
  const visible = active || isLoading;
  const displayedProgress = active ? progress : loadingProgress;
  const message = active
    ? item
      ? "در حال دریافت فایل‌های سه‌بعدی"
      : "در حال بارگذاری مدل"
    : loadingMessage;

  return (
    <div
      className={`loading-overlay${visible ? " is-visible" : ""}`}
      aria-hidden={!visible}
      aria-live="polite"
    >
      <div className="loading-mark">
        <span />
        <span />
        <span />
      </div>
      <p>{message}</p>
      <div
        className="loading-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(displayedProgress)}
      >
        <i style={{ width: `${displayedProgress}%` }} />
      </div>
      <small>{Math.round(displayedProgress)}%</small>
    </div>
  );
}
