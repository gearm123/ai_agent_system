"""Call a deployed agent endpoint from a Render cron service."""

from __future__ import annotations

import os
import sys

import httpx


def main() -> None:
    if len(sys.argv) < 3:
        raise SystemExit("Usage: python scripts/run_job.py <agent-name> <task>")
    agent = sys.argv[1]
    task = sys.argv[2]
    base = os.environ["APP_BASE_URL"].rstrip("/")
    key = os.environ["API_KEY"]  # company access key, not the server admin key
    customer_id = os.environ["CUSTOMER_ID"]
    response = httpx.post(
        f"{base}/jobs/{agent}",
        headers={"X-API-Key": key},
        json={"customer_id": customer_id, "task": task},
        timeout=180,
    )
    response.raise_for_status()
    print(response.text)


if __name__ == "__main__":
    main()
