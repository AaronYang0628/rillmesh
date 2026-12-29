"""No production sockets, SSH, DNS, or credentials. Opt into loopback with HAPROXY."""
import os
from pathlib import Path
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import primary_edge as edge
from prepare import load, render
from primary_mode import Status, Handler


class Primary(unittest.TestCase):
    def test_shared_primary_bundle_cannot_take_over_443_or_the_fleet(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "bundle"
            args = ("host-test", "SHA256:" + "A" * 43, "10.222.0.8", dest)
            with self.assertRaises(ValueError):
                render(load(), "p47", "edge-node3-demo", *args, primary=True)
            render(load(), "p47", "edge-node1-demo", *args, primary=True)
            self.assertFalse((dest / "fleet.json").exists())
            self.assertFalse(any(dest.rglob("*direct.service")))
            self.assertTrue((dest / "origin-host/metrics/token-p47-metrics.service").is_file())
            self.assertIn("os.setuid(65534)", (dest / "origin-host/metrics/sample_p47.py").read_text())
            self.assertIn("p47-load.json", (dest / "origin-host/metrics/collect.py").read_text())
            self.assertIn("/usr/local/bin/token-p47-gateway", (dest / "origin-host/verify-private.sh").read_text())
            self.assertIn("-listen=127.0.0.1:19843", (dest / "edge/token-p47-edge.service").read_text())
            self.assertIn("TOKEN_LIMIT_INSTANCE=p47", (dest / "origin-host/token-p47-origin.service").read_text())
            self.assertIn("limit-p47.sock", (dest / "origin-host/token-p47-limit.socket").read_text())
            self.assertNotIn("direct.service", (dest / "origin-host/verify-ingress.py").read_text())
            subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=dest, check=True)

    def test_dashboard_cannot_switch_or_receive_control_tickets(self):
        run = Mock(return_value={"mode": "passthrough", "ready": True})
        req = Mock(peer_uid=65532, path="/mode", command="POST")
        req.server.status = Status(run)
        Handler.do_POST(req)
        req._reply.assert_called_once_with(405, {})
        run.assert_not_called()
        req.command = "GET"
        Handler.do_GET(req)
        req._reply.assert_called_with(200, {"mode":"passthrough"})
        run.assert_called_once_with()

    def test_off_does_not_require_acceptance_or_health(self):
        with patch.object(edge, "status", side_effect=[("fallback", False), ("passthrough", False)]), \
                patch.object(edge, "ready", side_effect=AssertionError), patch.object(edge, "cli") as cli:
            self.assertEqual(edge.operate("off")["mode"], "passthrough")
            cli.assert_called_once_with("disable server token47_compression/edge")
        with patch.object(edge, "status", return_value=("passthrough", True)), \
                patch.object(edge, "ready", return_value=False), patch.object(edge, "cli") as cli:
            self.assertTrue(edge.operate("on")["locked"])
            cli.assert_not_called()

    @unittest.skipUnless(os.getenv("HAPROXY"), "use a disposable local HAProxy")
    def test_real_sni_health_fallback_and_existing_stream(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            ca = str(base / "cert.pem")
            key = str(base / "key.pem")
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=fixture", "-addext", f"subjectAltName=DNS:{edge.HOST},DNS:other.invalid",
                            "-keyout", key, "-out", ca], check=True, stderr=subprocess.DEVNULL)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(ca, key)
            client = ssl.create_default_context(cafile=ca)
            class Site(socketserver.StreamRequestHandler):
                def handle(self):
                    try:
                        with tls.wrap_socket(self.connection, server_side=True) as conn:
                            conn.settimeout(6)
                            while data := conn.recv(2048):
                                if data.startswith(b"GET /health "):
                                    code = b"200 OK" if self.server.up else b"503 Unavailable"
                                    conn.sendall(b"HTTP/1.1 " + code + b"\r\nContent-Length: 0\r\n\r\n")
                                    return
                                conn.sendall(self.server.marker)
                    except OSError:
                        pass
            def site(marker):
                server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Site)
                server.marker, server.up, server.daemon_threads = marker, True, True
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.server_close)
                self.addCleanup(server.shutdown)
                return server
            old, new, slb = site(b"old"), site(b"new"), site(b"slb")
            class Ready(socketserver.StreamRequestHandler):
                def handle(self):
                    self.connection.settimeout(2)
                    if self.rfile.readline().startswith(b"GET /ready "):
                        code = b"200 OK" if self.server.up else b"503 Unavailable"
                        self.wfile.write(b"HTTP/1.1 "+code+b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            ready = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Ready)
            ready.up, ready.daemon_threads = False, True
            threading.Thread(target=ready.serve_forever, daemon=True).start()
            self.addCleanup(ready.server_close)
            self.addCleanup(ready.shutdown)
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            source = f"""global
    nbthread 1
defaults
    mode tcp
    timeout connect 1s
    timeout client 10s
    timeout server 10s
frontend web_https
    bind 127.0.0.1:{port}
    tcp-request inspect-delay 2s
    tcp-request content accept if {{ req.ssl_hello_type 1 }}
    default_backend web_https_backend
backend web_https_backend
    server origin-host_wg 127.0.0.1:{old.server_address[1]} check inter 100ms rise 1
    server origin-host_ssh 127.0.0.1:{old.server_address[1]} check inter 100ms rise 1 backup
"""
            config = edge.schedule(edge.promote(edge.candidate(source)))
            with self.assertRaises(ValueError):
                edge.schedule(config)
            config = config.replace("/etc/ssl/certs/ca-certificates.crt", ca)
            config = config.replace("23443", str(slb.server_address[1])).replace("23444", str(ready.server_address[1]))
            config = config.replace(":19843 ", f":{new.server_address[1]} ").replace("inter 2s", "inter 100ms")
            path, master = base / "proxy.cfg", str(base / "master")
            path.write_text(config)
            def connect(host):
                return client.wrap_socket(socket.create_connection(("127.0.0.1", port), timeout=3), server_hostname=host)
            def probe(host=edge.HOST):
                with connect(host) as conn:
                    conn.sendall(b"probe")
                    return conn.recv(3)
            def wait_route(expected):
                for _ in range(60):
                    if probe() == expected:
                        return
                    time.sleep(0.05)
                self.fail("unexpected Token route")
            with patch.object(edge, "MASTER", master), patch.object(edge, "ready", return_value=True):
                proc = subprocess.Popen([os.environ["HAPROXY"], "-W", "-db", "-S", master, "-f", str(path)],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    for _ in range(100):
                        try:
                            if edge.status() == ("compressed", True):
                                break
                        except (OSError, KeyError):
                            pass
                        time.sleep(0.02)
                    self.assertEqual(edge.status(), ("compressed", True))
                    wait_route(b"new")
                    self.assertEqual(probe("other.invalid"), b"old")
                    ready.up = True
                    wait_route(b"slb")
                    self.assertEqual(probe("other.invalid"), b"old")
                    with connect(edge.HOST) as held:
                        held.sendall(b"one")
                        self.assertEqual(held.recv(3), b"slb")
                        ready.up = False
                        wait_route(b"new")
                        held.sendall(b"two")
                        self.assertEqual(held.recv(3), b"slb")
                    ready.up = True
                    wait_route(b"slb")
                    edge.cli("disable server token47_scheduler/front")
                    wait_route(b"new")
                    with connect(edge.HOST) as stream:
                        new.up = False
                        for _ in range(50):
                            if edge.status()[0] == "fallback":
                                break
                            time.sleep(0.05)
                        self.assertEqual(edge.status()[0], "fallback")
                        self.assertEqual(probe(), b"old")
                        new.up = True
                        stream.sendall(b"still open")
                        self.assertEqual(stream.recv(3), b"new")
                        for _ in range(50):
                            if edge.status()[0] == "compressed":
                                break
                            time.sleep(0.05)
                        self.assertEqual(probe(), b"new")
                        self.assertEqual(edge.operate("off")["mode"], "passthrough")
                        self.assertEqual(probe(), b"old")
                finally:
                    proc.terminate()
                    _, err = proc.communicate(timeout=5)
                    if proc.returncode not in (0, -15, 143):
                        print(err.decode()[:480], file=sys.stderr)
