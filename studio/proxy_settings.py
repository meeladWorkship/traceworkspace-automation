"""Operator-owned proxy profiles. The file and legacy environment format share a schema."""
import json
import os
import stat
from pathlib import Path


def profiles():
    configured_path = os.getenv("STUDIO_QA_PROXIES_FILE")
    try:
        if configured_path:
            path = Path(configured_path).expanduser()
            mode = path.stat()
            if (not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid()
                    or stat.S_IMODE(mode.st_mode) & 0o077 or mode.st_size > 65536):
                raise ValueError
            values = json.loads(path.read_text())
        else:
            values = json.loads(os.getenv("STUDIO_QA_PROXIES", "{}"))
        if not isinstance(values, dict):
            raise ValueError
        return values
    except (OSError, ValueError):
        raise ValueError("Proxy configuration unavailable. Use a private, operator-owned JSON file.") from None
