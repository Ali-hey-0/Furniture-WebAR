import { networkInterfaces } from "node:os";
import { NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const NON_LAN_INTERFACE_PATTERN =
  /(vpn|windscribe|tailscale|wireguard|wsl|vethernet|docker|hyper-v|loopback|tunnel|ppp|local area connection|default switch)/i;

function isPrivateIpv4(address: string): boolean {
  const octets = address.split(".").map(Number);
  if (
    octets.length !== 4 ||
    octets.some(
      (octet) => !Number.isInteger(octet) || octet < 0 || octet > 255
    )
  ) {
    return false;
  }
  const first = octets[0]!;
  const second = octets[1]!;
  return (
    first === 10 ||
    (first === 172 && second >= 16 && second <= 31) ||
    (first === 192 && second === 168)
  );
}

export function selectLanIpv4(
  interfaces: ReturnType<typeof networkInterfaces>
): string | null {
  const candidates = Object.entries(interfaces)
    .flatMap(([interfaceName, entries]) =>
      (entries ?? []).map((entry) => ({ entry, interfaceName }))
    )
    .filter(({ entry, interfaceName }) => {
      const prefixLength = Number(entry.cidr?.split("/")[1] ?? "32");
      return (
        entry.family === "IPv4" &&
        !entry.internal &&
        isPrivateIpv4(entry.address) &&
        prefixLength < 32 &&
        !NON_LAN_INTERFACE_PATTERN.test(interfaceName)
      );
    })
    .map(({ entry, interfaceName }) => {
      const normalizedName = interfaceName.trim().toLowerCase();
      let score = entry.address.startsWith("192.168.")
        ? 30
        : entry.address.startsWith("10.")
          ? 20
          : 10;
      if (
        normalizedName === "ethernet" ||
        normalizedName === "wi-fi" ||
        normalizedName === "wifi" ||
        normalizedName === "wlan" ||
        normalizedName === "en0" ||
        normalizedName === "eth0"
      ) {
        score += 100;
      }
      return { address: entry.address, score };
    })
    .sort((left, right) => right.score - left.score);
  return candidates[0]?.address ?? null;
}

function configuredOrigin(): string | null {
  const configured = process.env.MOBILE_VIEWER_ORIGIN?.trim();
  if (!configured) {
    return null;
  }
  const url = new URL(configured);
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("MOBILE_VIEWER_ORIGIN must use HTTP or HTTPS.");
  }
  return url.origin;
}

export async function GET(request: Request) {
  try {
    const explicitOrigin = configuredOrigin();
    if (explicitOrigin) {
      return NextResponse.json({
        origin: explicitOrigin,
        source: "configured"
      });
    }

    const requestUrl = new URL(request.url);
    const lanAddress = selectLanIpv4(networkInterfaces());
    if (!lanAddress) {
      return NextResponse.json({
        origin: requestUrl.origin,
        source: "request"
      });
    }
    const forwardedProtocol = request.headers
      .get("x-forwarded-proto")
      ?.split(",")[0]
      ?.trim();
    const protocol =
      forwardedProtocol === "https" ? "https:" : requestUrl.protocol;
    const port = requestUrl.port ? `:${requestUrl.port}` : "";
    return NextResponse.json({
      origin: `${protocol}//${lanAddress}${port}`,
      source: "lan"
    });
  } catch (error) {
    console.error("Mobile viewer origin discovery failed", {
      error: error instanceof Error ? error.message : String(error)
    });
    return NextResponse.json(
      { detail: "Mobile viewer origin is unavailable." },
      { status: 500 }
    );
  }
}
