// Which addresses are out on the internet, for everything that lets outside text choose where to connect.

import { BlockList, isIP } from "node:net";
import { networkInterfaces } from "node:os";

/** The eight 16-bit groups of an IPv6 address, or undefined if it is not one. */
function ipv6Groups(address: string): number[] | undefined {
  if (isIP(address) !== 6) return undefined;
  const text = address.split("%")[0].replace(/(\d+)\.(\d+)\.(\d+)\.(\d+)$/, (_, a, b, c, d) => `${((+a << 8) | +b).toString(16)}:${((+c << 8) | +d).toString(16)}`);
  const [head, tail] = text.split("::");
  const left = head ? head.split(":") : [];
  const right = tail ? tail.split(":") : [];
  const fill = tail === undefined ? [] : Array<string>(8 - left.length - right.length).fill("0");
  return [...left, ...fill, ...right].map((group) => Number.parseInt(group, 16));
}

/** On a network this computer is plugged into, whatever its range (some are numbered like public addresses). */
function onOwnNetwork(address: string): boolean {
  const own = new BlockList();
  for (const entry of Object.values(networkInterfaces()).flat()) {
    if (entry?.cidr) own.addSubnet(entry.address.split("%")[0], Number(entry.cidr.split("/")[1]), isIP(entry.address.split("%")[0]) === 6 ? "ipv6" : "ipv4");
  }
  return own.check(address, isIP(address) === 6 ? "ipv6" : "ipv4");
}

/** Anything that is not an ordinary public address: loopback, private, link-local, this network, tunnels and reserved. */
export function isPrivateAddress(address: string): boolean {
  const host = address.replace(/^\[|\]$/g, "").toLowerCase();
  const mapped = host.match(/^::ffff:(\d+\.\d+\.\d+\.\d+)$/);
  if (mapped) return isPrivateAddress(mapped[1]);
  const groups = ipv6Groups(host);
  if (groups) {
    // Only global unicast (2000::/3) is public. 6to4 and Teredo can carry a private IPv4 address inside.
    if ((groups[0] & 0xe000) !== 0x2000 || groups[0] === 0x2002 || (groups[0] === 0x2001 && groups[1] === 0)) return true;
    return onOwnNetwork(host);
  }
  const v4 = host.match(/^(\d+)\.(\d+)\.(\d+)\.(\d+)$/);
  if (!v4) return false;
  const [a, b, c] = [Number(v4[1]), Number(v4[2]), Number(v4[3])];
  if (a === 0 || a === 10 || a === 127) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && (b === 168 || (b === 0 && c === 0))) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 100 && b >= 64 && b <= 127) return true; // carrier-grade NAT
  if (a >= 224) return true; // multicast and reserved
  return onOwnNetwork(host);
}
