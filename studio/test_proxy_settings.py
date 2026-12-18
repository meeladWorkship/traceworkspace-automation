import json
import io
import stat
from contextlib import redirect_stdout
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from .proxy_diagnostic import configure, probe
from .proxy_settings import profiles


class ProxySettingsTests(unittest.TestCase):
    def test_local_entry_creates_a_private_file_and_prints_no_credentials(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "dataimpulse.json"
            sink = io.StringIO()
            with (patch("studio.proxy_diagnostic.DEFAULT_FILE", path),
                  patch("studio.proxy_diagnostic.sys.stdin.isatty", return_value=True),
                  patch("studio.proxy_diagnostic.sys.stderr.isatty", return_value=True),
                  patch("studio.proxy_diagnostic.getpass.getpass", side_effect=["hidden-user","hidden-pass"]),
                  redirect_stdout(sink)):
                configure("dataimpulse")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(json.loads(path.read_text())["dataimpulse"]["password"], "hidden-pass")
            self.assertEqual(sink.getvalue(), "Saved private proxy profile.\n")

    def test_private_file_and_sanitized_probe(self):
        with TemporaryDirectory() as root:
            path = Path(root) / "proxy.json"
            profile = {"server": "http://gw.dataimpulse.com:823", "username": "example",
                       "password": "synthetic-secret", "country": "CA",
                       "check_url": "https://qa.example.invalid/country"}
            path.write_text(json.dumps({"ca":profile}))
            path.chmod(0o644)
            with patch.dict(os.environ, {"STUDIO_QA_PROXIES_FILE":str(path)}):
                with self.assertRaisesRegex(ValueError, "private"):
                    profiles()
                path.chmod(0o600)
                with patch("studio.proxy_diagnostic.subprocess.run", side_effect=[
                    SimpleNamespace(stdout="192.0.2.1\n200",returncode=0),
                    SimpleNamespace(stdout='{"country":"CA"}\n200',returncode=0),
                ]) as http:
                    output = probe(profiles()["ca"], check_region=True)
            self.assertEqual(output["regional_accuracy"],"passed")
            self.assertIsNone(output["provider_billing"])
            self.assertNotIn("synthetic-secret",json.dumps(output))
            for call in http.call_args_list:
                self.assertNotIn("synthetic-secret",str(call.args))
                self.assertIn("synthetic-secret",call.kwargs["input"])
