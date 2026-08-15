import type { Metadata } from "next";
import { PrintableMarker } from "@/components/ar/PrintableMarker";

export const metadata: Metadata = {
  title: "نشانگر A4 واقعیت افزوده",
  description: "نشانگر قابل چاپ برای حالت WebAR بدون ARCore"
};

export default function MarkerPrintPage() {
  return <PrintableMarker />;
}
