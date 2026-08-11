"use client";

import { useEffect, useMemo, useState, type ChangeEvent } from "react";
import type { ProductViewDirection } from "@/lib/types";

const VIEW_SLOTS: ReadonlyArray<{
  id: ProductViewDirection;
  label: string;
  angle: string;
}> = [
  { id: "front", label: "جلو", angle: "۰ درجه" },
  { id: "left", label: "چپ", angle: "۹۰ درجه" },
  { id: "back", label: "پشت", angle: "۱۸۰ درجه" },
  { id: "right", label: "راست", angle: "۲۷۰ درجه" }
];

interface MultiViewUploaderProps {
  disabled?: boolean;
  onSubmit: (
    files: readonly File[],
    viewOrder: readonly ProductViewDirection[]
  ) => void;
}

export function MultiViewUploader({
  disabled = false,
  onSubmit
}: MultiViewUploaderProps) {
  const [views, setViews] = useState<
    Partial<Record<ProductViewDirection, File>>
  >({});
  const previews = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(views).map(([direction, file]) => [
          direction,
          URL.createObjectURL(file)
        ])
      ) as Partial<Record<ProductViewDirection, string>>,
    [views]
  );

  useEffect(
    () => () => {
      Object.values(previews).forEach((url) => URL.revokeObjectURL(url));
    },
    [previews]
  );

  const complete = VIEW_SLOTS.every(({ id }) => views[id]);
  const updateView = (
    direction: ProductViewDirection,
    event: ChangeEvent<HTMLInputElement>
  ) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (file) {
      setViews((current) => ({ ...current, [direction]: file }));
    }
  };

  return (
    <section className="multiview-uploader" aria-labelledby="multiview-title">
      <div className="multiview-heading">
        <div>
          <p className="eyebrow">حالت پیشنهادی کیفیت بالا</p>
          <h2 id="multiview-title">چهار نمای استاندارد محصول</h2>
        </div>
        <span>{Object.keys(views).length.toLocaleString("fa-IR")} / ۴</span>
      </div>
      <p>
        دوربین و ارتفاع ثابت باشد؛ تصاویر دقیقاً به ترتیب جلو، چپ، پشت و راست ثبت شوند.
      </p>
      <div className="multiview-grid">
        {VIEW_SLOTS.map(({ id, label, angle }) => (
          <label key={id} className={previews[id] ? "has-file" : ""}>
            <input
              type="file"
              accept=".jpg,.jpeg,.jfif,.png,.webp,image/jpeg,image/png,image/webp,image/jfif"
              onChange={(event) => updateView(id, event)}
              disabled={disabled}
            />
            {previews[id] ? (
              // eslint-disable-next-line @next/next/no-img-element
              <img src={previews[id]} alt={`نمای ${label} محصول`} />
            ) : (
              <i aria-hidden="true">＋</i>
            )}
            <strong>{label}</strong>
            <small>{views[id]?.name ?? angle}</small>
          </label>
        ))}
      </div>
      <button
        type="button"
        disabled={!complete || disabled}
        onClick={() =>
          onSubmit(
            VIEW_SLOTS.map(({ id }) => views[id]!),
            VIEW_SLOTS.map(({ id }) => id)
          )
        }
      >
        ساخت مدل با چهار نما
      </button>
      <small className="multiview-help">
        پس‌زمینه ساده، نور یکنواخت و محصول کامل در کادر؛ پوشش پلاستیکی و اجسام مزاحم حذف شوند.
      </small>
    </section>
  );
}

export { VIEW_SLOTS };
