import ipaddress
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from check_public import issues


class PublicTree(unittest.TestCase):
    def test_documentation_and_loopback_addresses(self):
        for address in ("192.0.2.1", "198.51.100.25", "203.0.113.22", "127.0.0.1", "2001:db8::8", "::1"):
            self.assertEqual(list(issues(address)), [])

    def test_public_hosts_even_in_generated_snippets(self):
        ipv4 = str(ipaddress.IPv4Address(0x01020304))
        ipv6 = str(ipaddress.IPv6Address((0x2600 << 112) + 1))
        for text in (f"https://{ipv4}:443", ipv4.replace(".", r"\."), f"[{ipv6}]:443"):
            self.assertIn("public IP", issues(text))
        self.assertIn("deployment domain", issues("host." + "space"))
        self.assertIn("DNS record", issues('{"recordId":"' + "8"*15 + '"}'))
