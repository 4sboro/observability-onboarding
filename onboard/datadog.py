"""Minimal Datadog API client: read-only calls used by discovery, checks and backtests."""

from __future__ import annotations

import time

import requests


class DatadogError(Exception):
    pass


class Datadog:
    def __init__(self, site: str, api_key: str | None, app_key: str | None, timeout: int = 30):
        if not api_key:
            raise DatadogError("DD_API_KEY is not set")
        self.base = f"https://api.{site}"
        self.api_key = api_key
        self.app_key = app_key
        self.timeout = timeout

    def _headers(self, app: bool = True) -> dict[str, str]:
        h = {"DD-API-KEY": self.api_key, "Accept": "application/json"}
        if app:
            if not self.app_key:
                raise DatadogError("DD_APP_KEY is not set")
            h["DD-APPLICATION-KEY"] = self.app_key
        return h

    def _get(self, path: str, params: dict | None = None, app: bool = True) -> requests.Response:
        return requests.get(self.base + path, headers=self._headers(app), params=params, timeout=self.timeout)

    # --- connection checks -------------------------------------------------
    def validate_api_key(self) -> tuple[bool, str]:
        r = self._get("/api/v1/validate", app=False)
        ok = r.status_code == 200 and r.json().get("valid") is True
        return ok, "API key valid" if ok else f"API key rejected (HTTP {r.status_code})"

    def check_read_access(self) -> tuple[bool, str]:
        r = self._get("/api/v1/monitor", params={"page": 0, "page_size": 1})
        if r.status_code == 200:
            return True, "application key can read monitors"
        return False, f"application key cannot read monitors (HTTP {r.status_code}: {r.text[:200]})"

    # --- reads --------------------------------------------------------------
    def metric_exists(self, name: str) -> bool:
        r = self._get(f"/api/v1/metrics/{name}")
        if r.status_code == 404:
            return False
        if r.status_code != 200:
            raise DatadogError(f"metric lookup {name}: HTTP {r.status_code}: {r.text[:200]}")
        return True

    def query(self, q: str, seconds_back: int) -> list[dict]:
        """Run a metric query over the last N seconds; returns the series list."""
        now = int(time.time())
        r = self._get("/api/v1/query", params={"from": now - seconds_back, "to": now, "query": q})
        if r.status_code != 200:
            raise DatadogError(f"query failed: HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        if body.get("status") == "error":
            raise DatadogError(f"query error: {body.get('error')}")
        return body.get("series", [])

    def has_data(self, q: str, minutes: int = 60) -> bool:
        for series in self.query(q, minutes * 60):
            if any(p[1] is not None for p in series.get("pointlist", [])):
                return True
        return False

    def monitors_with_tag(self, tag: str) -> list[dict]:
        """All monitors carrying a monitor tag, e.g. service:payments-api."""
        out, page = [], 0
        while True:
            r = self._get("/api/v1/monitor", params={"monitor_tags": tag, "page": page, "page_size": 100})
            if r.status_code != 200:
                raise DatadogError(f"monitor list failed: HTTP {r.status_code}: {r.text[:200]}")
            batch = r.json()
            out.extend(batch)
            if len(batch) < 100:
                return out
            page += 1
