import type { Metadata } from "next";
import { MarkerARViewer } from "@/components/ar/MarkerARViewer";
import {
  OFFLINE_FALLBACK_MANIFEST,
  OFFLINE_FALLBACK_MODEL_ID
} from "@/lib/fallbackManifest";

export const metadata: Metadata = {
  title: "واقعیت افزوده با نشانگر",
  description: "نمایش مبلمان با مقیاس ثابت روی نشانگر فیزیکی"
};

interface MarkerARPageProps {
  params: Promise<{ modelId: string }>;
  searchParams: Promise<{ manifest?: string | string[] }>;
}

export default async function MarkerARPage({
  params,
  searchParams
}: MarkerARPageProps) {
  const [{ modelId }, query] = await Promise.all([params, searchParams]);
  const encodedManifest = Array.isArray(query.manifest)
    ? query.manifest[0]
    : query.manifest;
  const initialManifest =
    modelId === OFFLINE_FALLBACK_MODEL_ID
      ? JSON.parse(JSON.stringify(OFFLINE_FALLBACK_MANIFEST))
      : undefined;

  return (
    <MarkerARViewer
      modelId={modelId}
      encodedManifest={encodedManifest}
      initialManifest={initialManifest}
    />
  );
}
