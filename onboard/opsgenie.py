"""Read-only OpsGenie checks: does the team exist, can we reach the API."""

from __future__ import annotations

import requests


class OpsGenie:
    def __init__(self, api_url: str, api_key: str | None, timeout: int = 30):
        if not api_key:
            raise ValueError("OPSGENIE_API_KEY is not set")
        self.base = api_url.rstrip("/")
        self.headers = {"Authorization": f"GenieKey {api_key}"}
        self.timeout = timeout

    def check_access(self) -> tuple[bool, str]:
        r = requests.get(f"{self.base}/v2/teams", headers=self.headers, timeout=self.timeout)
        if r.status_code == 200:
            return True, f"API reachable; {len(r.json().get('data', []))} teams visible"
        return False, f"HTTP {r.status_code}: {r.text[:200]}"

    def team_exists(self, name: str) -> bool:
        r = requests.get(
            f"{self.base}/v2/teams/{name}",
            headers=self.headers,
            params={"identifierType": "name"},
            timeout=self.timeout,
        )
        return r.status_code == 200
