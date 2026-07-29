import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";
import "@fontsource-variable/vazirmatn";
import "@/app/globals.css";

export const metadata: Metadata = {
  title: "آتلیه AR · پیکربندی مبلمان",
  description:
    "پیکربندی سه‌بعدی مبلمان و نمایش در واقعیت افزوده، بدون نیاز به نصب برنامه."
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 1,
  themeColor: "#ede7dc"
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="fa" dir="rtl" suppressHydrationWarning>
      <body suppressHydrationWarning>{children}</body>
    </html>
  );
}
