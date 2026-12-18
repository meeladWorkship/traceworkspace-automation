"""Run an authenticated DataImpulse connectivity and approved region probe."""
import argparse
import getpass
import ipaddress
import json
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path
import subprocess
from urllib.parse import urlsplit

from .proxy_settings import profiles


DEFAULT_FILE = Path(__file__).resolve().parent.parent / ".studio" / "dataimpulse.json"


def request(profile, url):
    options = {key: profile[key] for key in ("server", "username", "password")}
    if any(not isinstance(value, str) or not value or any(ord(char) < 32 for char in value)
           for value in options.values()):
        raise ValueError("Invalid proxy profile")
    # Keep proxy credentials out of process arguments and command output.
    cp = subprocess.run(
        ["curl", "-q", "--config", "-", "--silent", "--noproxy", "", "--proto", "=https",
         "--max-time", "12", "--max-filesize", "4096", "--write-out", "\n%{http_code}", url],
        input=f'proxy = {json.dumps(options["server"])}\n'
              f'proxy-user = {json.dumps(options["username"]+":"+options["password"])}\n',
        capture_output=True, text=True, timeout=15,
    )
    body, _, code = cp.stdout.rpartition("\n")
    if cp.returncode or code != "200":
        raise ValueError("Proxy request failed or returned an unexpected status")
    return body


def probe(profile, *, check_region=False):
    gateway = urlsplit(profile.get("server", ""))
    if (gateway.hostname != "gw.dataimpulse.com" or gateway.scheme not in {"http", "https"}
            or gateway.username is not None or not gateway.port or gateway.path not in ("", "/")
            or gateway.query or gateway.fragment):
        raise ValueError("Use the published DataImpulse gateway and an explicit port")
    region_url = profile.get("check_url") if check_region else None
    country = profile.get("country")
    if check_region and not region_url:
        raise ValueError("An approved country endpoint is required")
    if region_url:
        endpoint = urlsplit(region_url)
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.query or endpoint.fragment or not isinstance(country, str)
                or len(country) != 2 or not country.isascii() or not country.isalpha()):
            raise ValueError("Use an approved HTTPS country endpoint and two-letter expected country")
    ipaddress.ip_address(request(profile, "https://api.ipify.org/").strip())
    result = {"authenticated_connectivity": "passed", "regional_accuracy": "unavailable",
              "provider_usage": None, "provider_billing": None}
    if region_url:
        try:
            observed = json.loads(request(profile, region_url)).get("country", "")
        except (AttributeError, ValueError):
            observed = ""
        result["regional_accuracy"] = "passed" if isinstance(observed, str) and observed.upper()==country.upper() else "failed"
        result["expected_country"] = country.upper()
        result["observed_country"] = observed.upper() if (
            isinstance(observed, str) and len(observed)==2 and observed.isascii() and observed.isalpha()) else None
    return result


def configure(name):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("Credential entry requires an interactive terminal")
    path = DEFAULT_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    existing = {}
    if path.exists():
        previous = os.environ.get("STUDIO_QA_PROXIES_FILE")
        try:
            os.environ["STUDIO_QA_PROXIES_FILE"] = str(path)
            existing = profiles()
        finally:
            if previous is None:
                os.environ.pop("STUDIO_QA_PROXIES_FILE", None)
            else:
                os.environ["STUDIO_QA_PROXIES_FILE"] = previous
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        username = getpass.getpass("Proxy username (hidden): ")
        password = getpass.getpass("Proxy password (hidden): ")
    if not username or not password:
        raise ValueError("Both proxy credentials are required")
    original = existing.get(name, {})
    if not isinstance(original, dict):
        raise ValueError("Invalid saved proxy profile")
    existing[name] = {**original, "server": "http://gw.dataimpulse.com:823",
                      "username": username, "password": password}
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".proxy-")
    try:
        with os.fdopen(descriptor, "w") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(existing, handle, indent=2)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    print("Saved private proxy profile.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile")
    parser.add_argument("--configure", action="store_true", help="Enter credentials in a local terminal")
    parser.add_argument("--check-region", action="store_true", help="Use the configured, separately approved country endpoint")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", args.profile):
        parser.error("Invalid profile name")
    try:
        if args.configure:
            configure(args.profile)
            return 0
        os.environ.setdefault("STUDIO_QA_PROXIES_FILE", str(DEFAULT_FILE))
        result = probe(profiles()[args.profile], check_region=args.check_region)
    except (AttributeError, KeyError, OSError, ValueError, EOFError, getpass.GetPassWarning, subprocess.SubprocessError):
        parser.exit(1, "DataImpulse diagnostic failed or a private proxy profile is missing.\n")
    print(json.dumps(result))
    return int(result["regional_accuracy"]=="failed")


if __name__ == "__main__":
    raise SystemExit(main())
