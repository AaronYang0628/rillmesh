import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import expansion_public as public


class Public(unittest.TestCase):
    def test_routing_and_credentials_are_site_specific(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, prefix in (("47","p47"), ("115","secondary"), ("120","wrq"),
                                 ("e04","e04"), ("e05","e05")):
                root = Path(folder)/name
                public.render(name,root)
                chain = f"/etc/token-{prefix}/public/"
                unit = (root/"front.conf").read_text()
                self.assertIn(chain+"fullchain.pem", unit)
                self.assertIn(chain+"privkey.pem", unit)
                self.assertNotIn("/etc/traffic-slb/front.key",unit)
                self.assertIn(chain+"fullchain.pem",(root/"traffic-slb-cert").read_text())
                subprocess.run(["bash","-n",root/"traffic-slb-cert"],check=True)
                router = root/"direct.conf"
                if name=="47":
                    self.assertFalse(router.exists())
                    self.assertNotIn("/usr/bin",unit)
                else:
                    flag = "-direct-test" if name=="115" else "-dedicated"
                    self.assertIn(f"/opt/token-{prefix}/candidate/token-direct {flag} -slb",router.read_text())
                with self.assertRaises(ValueError):
                    public.render(name,root)
