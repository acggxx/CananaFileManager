#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal DHCP server bound strictly to the USB RNDIS interface.

- Assigns addresses in 10.7.0.2 .. 10.7.0.20 only on the USB gadget interface
  (via SO_BINDTODEVICE), never touching Wi-Fi or Ethernet interfaces.
- Deliberately does NOT send option 3 (router) or option 6 (DNS), so plugging in
  the USB cable never steals or breaks the PC's default internet gateway.
- Pure stdlib, tiny memory footprint, runs only while USB wired mode is ON.
"""
import fcntl
import os
import socket
import struct
import sys
import time

COOKIE = b"\x63\x82\x53\x63"


def parse_options(data):
    opts = {}
    i = 0
    while i < len(data):
        code = data[i]
        if code == 255:
            break
        if code == 0:
            i += 1
            continue
        if i + 1 >= len(data):
            break
        ln = data[i + 1]
        opts[code] = data[i + 2:i + 2 + ln]
        i += 2 + ln
    return opts


def build_reply(msg_type, xid, flags, chaddr, yiaddr_str, server_ip):
    pkt = struct.pack("!BBBBIHH4s4s4s4s",
                      2, 1, 6, 0, xid, 0, flags,
                      b"\x00" * 4,
                      socket.inet_aton(yiaddr_str),
                      socket.inet_aton(server_ip),
                      b"\x00" * 4)
    pkt += chaddr[:16]
    pkt += b"\x00" * 192          # sname(64) + file(128) -> exactly 236 bytes
    pkt += COOKIE
    opts = [
        (53, bytes([msg_type])),
        (54, socket.inet_aton(server_ip)),
        (51, struct.pack("!I", 3600)),
        (1, socket.inet_aton("255.255.255.0")),
    ]
    for k, v in opts:
        pkt += bytes([k, len(v)]) + v
    pkt += b"\xff"
    return pkt


def main():
    iface = sys.argv[1] if len(sys.argv) > 1 else "usb0"
    server_ip = sys.argv[2] if len(sys.argv) > 2 else "10.7.0.1"
    pool = ["10.7.0.%d" % i for i in range(2, 21)]
    leases = {}

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # SO_BINDTODEVICE = 25 on Linux
    s.setsockopt(socket.SOL_SOCKET, 25, iface.encode("utf-8") + b"\x00")
    s.bind(("0.0.0.0", 67))
    print("DHCP ready on %s (%s)" % (iface, server_ip), flush=True)

    while True:
        try:
            data, _addr = s.recvfrom(4096)
        except OSError as e:
            time.sleep(0.5)
            continue
        if len(data) < 240 or data[236:240] != COOKIE:
            continue
        xid = struct.unpack("!I", data[4:8])[0]
        flags = struct.unpack("!H", data[10:12])[0]
        chaddr = data[28:44]
        mac = ":".join("%02x" % b for b in chaddr[:6])
        opts = parse_options(data[240:])
        mtype = opts.get(53, b"\x00")[0]
        print("RX type=%d mac=%s" % (mtype, mac), flush=True)

        if mtype == 1:  # DISCOVER
            ip = leases.get(mac) or pool[0]
            # avoid giving an IP already leased to another MAC
            used = set(leases.values())
            if ip in used:
                for cand in pool:
                    if cand not in used:
                        ip = cand
                        break
            leases[mac] = ip
            reply = build_reply(2, xid, flags, chaddr, ip, server_ip)
            s.sendto(reply, ("255.255.255.255", 68))
        elif mtype == 3:  # REQUEST
            ip = leases.get(mac) or pool[0]
            req_ip = opts.get(50)
            if req_ip and socket.inet_ntoa(req_ip).startswith("10.7.0."):
                ip = socket.inet_ntoa(req_ip)
            leases[mac] = ip
            reply = build_reply(5, xid, flags, chaddr, ip, server_ip)
            s.sendto(reply, ("255.255.255.255", 68))
            print("ACK mac=%s -> ip=%s at %s" % (
                mac, ip, time.strftime("%H:%M:%S")), flush=True)
        elif mtype == 7:  # RELEASE
            leases.pop(mac, None)


if __name__ == "__main__":
    main()
