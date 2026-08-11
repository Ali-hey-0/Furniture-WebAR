"use client";

import { useCallback, useEffect, useState } from "react";
import { pipelineApiClient } from "@/lib/apiClient";
import type { ConfiguratorManifest, StoredProduct } from "@/lib/types";

interface SavedModelLibraryProps {
  onClose: () => void;
  onSelect: (manifest: ConfiguratorManifest) => void;
}

function formatDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "زمان نامشخص"
    : new Intl.DateTimeFormat("fa-IR", {
        dateStyle: "medium",
        timeStyle: "short"
      }).format(date);
}

export function SavedModelLibrary({
  onClose,
  onSelect
}: SavedModelLibraryProps) {
  const [items, setItems] = useState<StoredProduct[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setItems(await pipelineApiClient.listStoredModels(40));
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : "دریافت مدل‌های ذخیره‌شده ممکن نشد."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="model-library-backdrop" role="presentation">
      <section
        className="model-library"
        role="dialog"
        aria-modal="true"
        aria-labelledby="saved-models-title"
      >
        <header>
          <div>
            <p className="eyebrow">خروجی‌های آماده S3</p>
            <h2 id="saved-models-title">مدل‌های ذخیره‌شده</h2>
            <small>مدل قبلی را بدون مصرف دوباره اعتبار Tripo باز کنید.</small>
          </div>
          <button type="button" onClick={onClose} aria-label="بستن کتابخانه">
            ×
          </button>
        </header>

        {loading ? (
          <p className="model-library-state" aria-busy="true">
            در حال دریافت فهرست مدل‌ها…
          </p>
        ) : error ? (
          <div className="model-library-state is-error" role="alert">
            <p>{error}</p>
            <button type="button" onClick={() => void load()}>
              تلاش دوباره
            </button>
          </div>
        ) : items.length === 0 ? (
          <p className="model-library-state">
            هنوز مدل تأییدشده‌ای در فضای ذخیره‌سازی وجود ندارد.
          </p>
        ) : (
          <div className="model-library-grid">
            {items.map(({ manifest, created_at: createdAt }) => (
              <article key={manifest.model_id}>
                <div className="model-library-card-heading">
                  <span>{manifest.qa_status === "scale_warning" ? "نیازمند بررسی" : "تأیید QA"}</span>
                  <time dateTime={createdAt}>{formatDate(createdAt)}</time>
                </div>
                <bdi title={manifest.model_id}>{manifest.model_id}</bdi>
                <dl>
                  <div>
                    <dt>عرض</dt>
                    <dd>{manifest.dimensions.width_m.toFixed(2)} m</dd>
                  </div>
                  <div>
                    <dt>ارتفاع</dt>
                    <dd>{manifest.dimensions.height_m.toFixed(2)} m</dd>
                  </div>
                  <div>
                    <dt>عمق</dt>
                    <dd>{manifest.dimensions.depth_m.toFixed(2)} m</dd>
                  </div>
                </dl>
                <p>
                  {manifest.geometry_provenance?.source_count ?? 1} نما ·{" "}
                  {manifest.geometry_provenance?.provider ?? "pipeline"} ·{" "}
                  {manifest.payload_size_mb.toFixed(2)} MB
                </p>
                <button
                  type="button"
                  onClick={() => onSelect(manifest)}
                >
                  انتخاب و نمایش مدل
                </button>
              </article>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
