#!/usr/bin/env python3
"""整棵程序樹的外連稽核（M18-W2-01b）：解析 `strace -f` 輸出。

Python audit hook 只看得到載入它的 Python 程序；原生執行檔（Blender／Godot／Chromium）與清掉環境的子程序看不到。
另外，HTTP(S)_PROXY 指到 127.0.0.1:9 時，外連嘗試在 syscall 層是 loopback 連線，所以這裡一併把它算成違規。

分類：
- external   ：connect／sendto／sendmsg 的目的地不是 loopback。
- proxy_sink ：連到 127.0.0.1:9（discard），代表某個程序嘗試經 proxy 外連。
- dns        ：送往 53 埠封包裡的查詢名稱（排除 localhost 與本機主機名稱）。

用法：python3 scripts/net_tree_audit.py <trace 檔>      # 有 external／proxy_sink／dns 就回傳 1
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import sys

STRACE_ARGS = ["-f", "-yy", "-s", "256", "-e", "trace=connect,sendto,sendmsg,sendmmsg,execve"]
PROXY_SINK = ("127.0.0.1", 9)
# Chromium 判斷 IPv6 可達性用的 UDP connect()：只查路由表、不送封包，且瀏覽器旗標關不掉。只有「UDP + connect + 這個位址」列為資訊。
UDP_ROUTE_PROBE = "2001:4860:4860::8888"
_HOSTNAME = re.compile(r"^[A-Za-z0-9._-]+$")

_PID = re.compile(r"^(\d+)\s+")
_EXEC = re.compile(r'execve\("([^"]+)"')
_V4 = re.compile(r'sin_port=htons\((\d+)\), sin_addr=inet_addr\("([^"]+)"\)')
_V6 = re.compile(r'sin6_port=htons\((\d+)\).*?inet_pton\(AF_INET6, "([^"]+)"')
_PAYLOAD = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _is_loopback(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_loopback or ip.is_unspecified


def _dns_name(raw: str) -> str | None:
    """從 strace 跳脫字串還原 DNS 查詢名稱（header 12 bytes 後接 length-prefixed labels）。"""
    try:
        data = raw.encode("latin-1").decode("unicode_escape").encode("latin-1")
    except (UnicodeError, ValueError):
        return None
    i, labels = 12, []
    while i < len(data) and data[i]:
        n = data[i]
        if n > 63 or i + 1 + n > len(data):
            return None
        labels.append(data[i + 1:i + 1 + n].decode("ascii", errors="replace"))
        i += 1 + n
    return ".".join(labels) if labels else None


def analyze(trace_path: str) -> dict:
    own = {"localhost", socket.gethostname().lower()}
    exe: dict[str, str] = {}
    external: dict[tuple, int] = {}
    sink: dict[tuple, int] = {}
    dns: dict[tuple, int] = {}
    probes: dict[tuple, int] = {}
    udp53: set[tuple[str, str]] = set()      # (pid, fd) 已 connect 到 53 埠的 socket
    connects = 0
    pids: set[str] = set()
    with open(trace_path, encoding="latin-1") as f:
        for line in f:
            m = _PID.match(line)
            pid = m.group(1) if m else "0"
            pids.add(pid)
            e = _EXEC.search(line)
            if e and "= -1" not in line:
                exe[pid] = os.path.basename(e.group(1))
                continue
            call = re.search(r"\b(connect|sendto|sendmsg|sendmmsg)\((\d+)", line)
            if not call:
                continue
            name, fd = call.group(1), call.group(2)
            dest = None
            for rx in (_V4, _V6):
                d = rx.search(line)
                if d:
                    dest = (d.group(2), int(d.group(1)))
                    break
            who = exe.get(pid, "?")
            if dest:
                if name == "connect":
                    connects += 1
                addr, port = dest
                if port == 53 and name == "connect":
                    udp53.add((pid, fd))
                if not _is_loopback(addr):
                    proto = "udp" if "<UDP" in line else "tcp"
                    k = (who, name, proto, addr, port)
                    bucket = probes if (name, proto, addr) == ("connect", "udp", UDP_ROUTE_PROBE) else external
                    bucket[k] = bucket.get(k, 0) + 1
                elif dest == PROXY_SINK:
                    sink[(who,)] = sink.get((who,), 0) + 1
            if name != "connect" and ((dest and dest[1] == 53) or (pid, fd) in udp53 or (dest is None and ":53]>" in line)):
                for payload in _PAYLOAD.findall(line):
                    q = _dns_name(payload)
                    if q and _HOSTNAME.match(q) and q.lower() not in own:
                        dns[(who, q)] = dns.get((who, q), 0) + 1
    res = {
        "processes_traced": len(pids),
        "inet_connects": connects,
        "external": [{"exe": k[0], "syscall": k[1], "proto": k[2], "addr": k[3], "port": k[4], "count": v} for k, v in sorted(external.items())],
        "proxy_sink": [{"exe": k[0], "count": v} for k, v in sorted(sink.items())],
        "udp_route_probes": sum(probes.values()),
        "dns": [{"exe": k[0], "name": k[1], "count": v} for k, v in sorted(dns.items())],
    }
    res["violations"] = len(res["external"]) + len(res["proxy_sink"]) + len(res["dns"])
    return res


if __name__ == "__main__":
    out = analyze(sys.argv[1])
    print(json.dumps(out, ensure_ascii=False, indent=1))
    sys.exit(1 if out["violations"] else 0)
