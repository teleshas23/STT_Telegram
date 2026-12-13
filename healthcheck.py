"""Simple healthcheck for container orchestration (stdlib only)."""

from __future__ import annotations

import os
import sys
import urllib.request


def main() -> int:
    url = os.getenv("HEALTHCHECK_URL", "http://localhost:8501/_stcore/health")
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return 0 if 200 <= response.status < 400 else 1
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
