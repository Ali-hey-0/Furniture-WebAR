import type { Metadata } from "next";
import { MobileARViewer } from "@/components/ar/MobileARViewer";
import {
  OFFLINE_FALLBACK_MANIFEST,
  OFFLINE_FALLBACK_MODEL_ID
} from "@/lib/fallbackManifest";

export const metadata: Metadata = {
  title: "نمای واقعیت افزوده مبلمان",
  description: "قرار دادن مبلمان در فضای واقعی با مقیاس یک‌به‌یک"
};

interface ARPageProps {
  params: Promise<{ modelId: string }>;
  searchParams: Promise<{
    manifest?: string | string[];
  }>;
}

export default async function ARPage({
  params,
  searchParams
}: ARPageProps) {
  const [{ modelId }, query] = await Promise.all([params, searchParams]);
  const encodedManifest = Array.isArray(query.manifest)
    ? query.manifest[0]
    : query.manifest;
  const initialManifest =
    modelId === OFFLINE_FALLBACK_MODEL_ID
      ? JSON.parse(
          JSON.stringify(OFFLINE_FALLBACK_MANIFEST)
        )
      : undefined;

  return (
    <MobileARViewer
      modelId={modelId}
      encodedManifest={encodedManifest}
      initialManifest={initialManifest}
    />
  );
}
