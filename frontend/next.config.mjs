import path from "node:path";
import os from "node:os";
import { fileURLToPath } from "node:url";

const frontendRoot = path.dirname(fileURLToPath(import.meta.url));
const lanDevOrigins = Object.values(os.networkInterfaces())
  .flatMap((interfaces) => interfaces ?? [])
  .filter(
    (address) =>
      address.family === "IPv4" &&
      !address.internal &&
      !address.address.startsWith("169.254.")
  )
  .map((address) => address.address);
const configuredDevOrigins = (
  process.env.NEXT_PUBLIC_DEV_ORIGINS ?? ""
)
  .split(",")
  .map((origin) => origin.trim())
  .filter(Boolean);

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  devIndicators: false,
  allowedDevOrigins: [
    "127.0.0.1",
    "localhost",
    ...lanDevOrigins,
    ...configuredDevOrigins
  ],
  poweredByHeader: false,
  output: "standalone",
  outputFileTracingRoot: frontendRoot,
  compress: true,
  experimental: {
    optimizePackageImports: ["@react-three/drei", "three"]
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          {
            key: "Permissions-Policy",
            value: "camera=(self), microphone=(), geolocation=()"
          },
          { key: "X-Frame-Options", value: "SAMEORIGIN" }
        ]
      },
      {
        source: "/mocks/fallback_sofa.usdz",
        headers: [
          { key: "Content-Type", value: "model/vnd.usdz+zip" },
          {
            key: "Content-Disposition",
            value: "inline; filename=\"fallback_sofa.usdz\""
          },
          { key: "Cache-Control", value: "public, max-age=86400" }
        ]
      },
      {
        source: "/basis/:path*",
        headers: [
          {
            key: "Cross-Origin-Resource-Policy",
            value: "same-origin"
          },
          {
            key: "Cache-Control",
            value: "public, max-age=31536000, immutable"
          }
        ]
      },
      {
        source: "/vendor/arjs/:path*",
        headers: [
          {
            key: "Cross-Origin-Resource-Policy",
            value: "same-origin"
          },
          {
            key: "Cache-Control",
            value: "public, max-age=31536000, immutable"
          }
        ]
      }
    ];
  }
};

export default nextConfig;
