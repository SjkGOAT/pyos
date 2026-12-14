import socket
import time
from collections import Counter

import psutil

from .common import output, port, positive_float, positive_int


def interfaces():
    stats = psutil.net_if_stats()
    rows = []
    for name, addresses in sorted(psutil.net_if_addrs().items()):
        adapter = stats.get(name)
        ips = [item.address for item in addresses if item.family in (socket.AF_INET, socket.AF_INET6)]
        rows.append({
            "name": name, "up": adapter.isup if adapter else None, "addresses": ips,
            "speed_mbps": adapter.speed if adapter and adapter.speed else None,
            "mtu": adapter.mtu if adapter else None,
        })
    return rows


def status():
    counters = psutil.net_io_counters()
    adapters = interfaces()
    return {"interfaces_up": sum(row["up"] is True for row in adapters), "interfaces": adapters,
            "traffic": counters._asdict() if counters else None}


def connections():
    counts = Counter(("tcp" if conn.type == socket.SOCK_STREAM else "udp", conn.status)
                     for conn in psutil.net_connections(kind="inet"))
    return [{"protocol": proto, "status": state, "count": count}
            for (proto, state), count in sorted(counts.items())]


def dns(host):
    start = time.perf_counter()
    records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses = sorted({entry[4][0] for entry in records})
    elapsed = round((time.perf_counter() - start) * 1000, 2)
    return {"host": host, "addresses": addresses, "elapsed_ms": elapsed}


def check(args):
    results = []
    for _ in range(args.count):
        start = time.perf_counter()
        try:
            with socket.create_connection((args.host, args.port), timeout=args.timeout):
                results.append({"latency_ms": round((time.perf_counter() - start) * 1000, 2)})
        except OSError as exc:
            results.append({"error": str(exc)})
    times = [row["latency_ms"] for row in results if "latency_ms" in row]
    output({
        "host": args.host, "port": args.port, "connected": bool(times), "attempts": results,
        "successful": len(times), "failed": len(results) - len(times),
        "minimum_ms": min(times, default=None), "maximum_ms": max(times, default=None),
        "average_ms": round(sum(times) / len(times), 2) if times else None,
    }, args)
    return int(not times)


def register(commands):
    parser = commands.add_parser("network", help="Inspect local networking and check connectivity.")
    actions = parser.add_subparsers(dest="network_action", required=True)
    actions.add_parser("status", help="Show adapters and traffic totals.")
    actions.add_parser("interfaces", help="List interfaces and assigned addresses.")
    actions.add_parser("connections", help="Count local connections by protocol and state.")
    lookup = actions.add_parser("dns", help="Resolve a host with the system resolver.")
    lookup.add_argument("host")
    parser.set_defaults(func=show)
    for name, help_text in (("connect", "Check a TCP connection."), ("latency", "Measure TCP latency.")):
        command = actions.add_parser(name, help=help_text)
        command.add_argument("host")
        command.add_argument("--port", type=port, default=443, help="TCP port (443).")
        command.add_argument("--timeout", type=positive_float, default=3, help="Timeout in seconds (3).")
        if name == "latency":
            command.add_argument("--count", type=positive_int, default=4)
        else:
            command.set_defaults(count=1)
        command.set_defaults(func=check)


def show(args):
    readers = {"status": status, "interfaces": interfaces, "connections": connections,
               "dns": lambda: dns(args.host)}
    output(readers[args.network_action](), args)
