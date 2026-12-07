import os
import tempfile
import unittest
from pathlib import Path
from player_config import Pairing, https_origin, load, save


class PairingTests(unittest.TestCase):
    def setUp(self):
        self.pairing = Pairing("https://Portal.Example.org:443/", 42, "a" * 43)

    def test_https_origin_only(self):
        self.assertEqual(self.pairing.origin, "https://portal.example.org")
        for value in ("http://example.org", "https://user:pass@example.org",
                      "https://example.org/signage", "https://example.org?x=1",
                      "https://example.org:0", "https://bad host.org"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                https_origin(value)

    def test_bearer_only_on_exact_own_display(self):
        self.assertEqual(self.pairing.request_kind(self.pairing.url("display")), "display")
        for url in ("https://portal.example.org.evil.test/signage/api/device/42/display",
                    "https://portal.example.org/signage/api/device/43/display",
                    "https://portal.example.org/signage/api/device/42/display?token=other",
                    "https://portal.example.org/signage/api/device/42/heartbeat",
                    "https://portal.example.org/login",
                    "file:///tmp/secret"):
            with self.subTest(url=url):
                self.assertIsNone(self.pairing.request_kind(url))
        self.assertEqual(self.pairing.request_kind("https://portal.example.org/static/signage-display.js"), "asset")
        self.assertEqual(self.pairing.request_kind("https://portal.example.org/org/2/logo"), "asset")

    def test_pairing_round_trip_and_secret_not_in_repr(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "config" / "player.json"
            save(path, self.pairing)
            self.assertEqual(load(path), self.pairing)
            self.assertNotIn(self.pairing.token, repr(self.pairing))
            self.assertNotIn(self.pairing.token, self.pairing.url("display"))
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                path.chmod(0o644)
                with self.assertRaises(ValueError):
                    load(path)

    def test_invalid_pairing_rejected(self):
        for device, token in ((0, "a" * 43), (True, "a" * 43),
                              (42, "short"), (42, "a" * 42 + "\n")):
            with self.subTest(device=device), self.assertRaises(ValueError):
                Pairing("https://example.org", device, token)


if __name__ == "__main__":
    unittest.main()
