import { describe, expect, it } from "vitest";
import { selectLanIpv4 } from "@/app/api/ar/mobile-origin/route";

describe("mobile AR origin discovery", () => {
  it("selects a private, non-loopback IPv4 address", () => {
    expect(
      selectLanIpv4({
        Loopback: [
          {
            address: "127.0.0.1",
            netmask: "255.0.0.0",
            family: "IPv4",
            mac: "00:00:00:00:00:00",
            internal: true,
            cidr: "127.0.0.1/8"
          }
        ],
        Ethernet: [
          {
            address: "192.168.1.24",
            netmask: "255.255.255.0",
            family: "IPv4",
            mac: "01:02:03:04:05:06",
            internal: false,
            cidr: "192.168.1.24/24"
          }
        ]
      })
    ).toBe("192.168.1.24");
  });

  it("does not expose public or loopback interfaces", () => {
    expect(
      selectLanIpv4({
        Public: [
          {
            address: "203.0.113.8",
            netmask: "255.255.255.0",
            family: "IPv4",
            mac: "01:02:03:04:05:06",
            internal: false,
            cidr: "203.0.113.8/24"
          }
        ]
      })
    ).toBeNull();
  });

  it("prefers the physical LAN adapter over VPN and virtual adapters", () => {
    expect(
      selectLanIpv4({
        "Windscribe VPN": [
          {
            address: "10.186.227.226",
            netmask: "255.255.255.255",
            family: "IPv4",
            mac: "01:02:03:04:05:06",
            internal: false,
            cidr: "10.186.227.226/32"
          }
        ],
        "vEthernet (WSL)": [
          {
            address: "172.19.224.1",
            netmask: "255.255.240.0",
            family: "IPv4",
            mac: "01:02:03:04:05:07",
            internal: false,
            cidr: "172.19.224.1/20"
          }
        ],
        Ethernet: [
          {
            address: "192.168.201.82",
            netmask: "255.255.254.0",
            family: "IPv4",
            mac: "01:02:03:04:05:08",
            internal: false,
            cidr: "192.168.201.82/23"
          }
        ]
      })
    ).toBe("192.168.201.82");
  });
});
