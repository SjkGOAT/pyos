import json
import socket
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pyos import api, network
from tests.support import CliTest


class NetworkTests(CliTest):
    def setUp(self):
        super().setUp()
        self.settings()

    def test_interface_addresses_and_missing_stats(self):
        ip = SimpleNamespace(family=socket.AF_INET, address="127.0.0.1")
        adapter = SimpleNamespace(isup=True, mtu=1500, speed=0)
        with (
            patch.object(network.psutil, "net_if_stats", return_value={"lo": adapter}),
            patch.object(network.psutil, "net_if_addrs", return_value={"lo": [ip], "unknown": []}),
            patch.object(network.psutil, "net_io_counters", return_value=None),
        ):
            result = self.cli("network", "status")
        self.assertEqual(result["interfaces_up"], 1)
        self.assertIsNone(result["traffic"])
        local, unknown = result["interfaces"]
        self.assertEqual(local["addresses"], ["127.0.0.1"])
        self.assertIsNone(local["speed_mbps"])
        self.assertIsNone(unknown["up"])

    def test_local_connection_counts(self):
        tcp = SimpleNamespace(type=socket.SOCK_STREAM, status="ESTABLISHED")
        udp = SimpleNamespace(type=socket.SOCK_DGRAM, status="NONE")
        with patch.object(network.psutil, "net_connections", return_value=[tcp, udp, tcp]):
            rows = self.cli("network", "connections")
        self.assertEqual(rows, [{"protocol": "tcp", "status": "ESTABLISHED", "count": 2},
                                {"protocol": "udp", "status": "NONE", "count": 1}])

    def test_dns_uses_resolver_and_deduplicates_addresses(self):
        records = [(None, None, None, None, (ip, 0)) for ip in ("::1", "127.0.0.1", "::1")]
        with patch.object(socket, "getaddrinfo", return_value=records):
            result = self.cli("network", "dns", "localhost")
        self.assertEqual(result["addresses"], ["127.0.0.1", "::1"])
        self.assertGreaterEqual(result["elapsed_ms"], 0)

    def test_latency_counts_failed_attempts_separately(self):
        with (
            patch.object(socket, "create_connection", side_effect=[OSError("offline"), MagicMock()]),
            patch.object(network.time, "perf_counter", side_effect=[1, 2, 2.125]),
        ):
            result = self.cli("network", "latency", "localhost", "--count", 2)
        self.assertEqual((result["successful"], result["failed"]), (1, 1))
        self.assertEqual(result["average_ms"], 125)
        with patch.object(socket, "create_connection", side_effect=OSError("offline")):
            result = self.cli("network", "connect", "localhost", code=1)
        self.assertFalse(result["connected"])
        self.assertIsNone(result["average_ms"])

    def test_invalid_ports_are_usage_errors(self):
        for command in (("network", "connect", "localhost"), ("api", "serve")):
            with self.subTest(command=command):
                self.assertIn("65535", self.cli(*command, "--port", 65536, code=2)["error"])

    def test_local_api_and_connectivity(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), api.Handler)
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        connected = self.cli("network", "connect", "127.0.0.1", "--port", server.server_port)
        self.assertTrue(connected["connected"])

        def request(method, path, status):
            client = HTTPConnection(*server.server_address, timeout=5)
            try:
                client.request(method, path)
                response = client.getresponse()
                self.assertEqual(response.status, status)
                self.assertEqual(response.getheader("Content-Type"), "application/json")
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                payload = response.read()
                return json.loads(payload) if payload else None
            finally:
                client.close()

        self.assertEqual(request("GET", "/", 200)["routes"], list(api.ROUTES))
        self.assertIn("uptime_seconds", request("GET", "/system/uptime", 200))
        self.assertIsNone(request("HEAD", "/", 200))
        self.assertIn("error", request("GET", "/missing", 404))
        self.assertIn("error", request("POST", "/", 405))
        with patch.dict(api.ROUTES, {"/monitor": MagicMock(side_effect=OSError)}):
            self.assertIn("error", request("GET", "/monitor", 503))
