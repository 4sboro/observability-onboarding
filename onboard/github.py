"""Open a pull request with generated files, using a token with write access to one repo.

Start with a fine-grained personal access token limited to the monitoring repo
(contents: read/write, pull requests: read/write). Move to a GitHub App before
production; only the token source changes.
"""

from __future__ import annotations

import base64

import requests

API = "https://api.github.com"


class GitHubError(Exception):
    pass


class GitHub:
    def __init__(self, repo: str | None, token: str | None, timeout: int = 30):
        if not repo:
            raise GitHubError("github.repo is not set in the config file")
        if not token:
            raise GitHubError("GITHUB_TOKEN is not set")
        self.repo = repo
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self.timeout = timeout

    def _req(self, method: str, path: str, **kw) -> requests.Response:
        return requests.request(method, f"{API}/repos/{self.repo}{path}", headers=self.headers, timeout=self.timeout, **kw)

    def check_access(self) -> tuple[bool, str]:
        r = self._req("GET", "")
        if r.status_code != 200:
            return False, f"cannot read {self.repo} (HTTP {r.status_code})"
        perms = r.json().get("permissions", {})
        if not perms.get("push"):
            return False, f"can read {self.repo} but cannot push branches (needed to open PRs)"
        # GitHub reports the token owner's role on the repo here, not the token's own scopes,
        # so a repo owner always shows admin. Keep the token itself limited to contents + PRs.
        return True, f"read and push OK on {self.repo}"

    def open_pr(self, base: str, branch: str, files: dict[str, str], title: str, body: str) -> str:
        """Create branch from base, commit files (path -> text), open a PR. Returns the PR URL."""
        r = self._req("GET", f"/git/ref/heads/{base}")
        if r.status_code != 200:
            raise GitHubError(f"base branch {base} not found (HTTP {r.status_code})")
        base_sha = r.json()["object"]["sha"]

        r = self._req("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": base_sha})
        if r.status_code not in (201, 422):  # 422 = branch exists; reuse it
            raise GitHubError(f"cannot create branch {branch}: HTTP {r.status_code}: {r.text[:200]}")

        for path, content in sorted(files.items()):
            existing = self._req("GET", f"/contents/{path}", params={"ref": branch})
            payload = {
                "message": f"onboard: update {path}",
                "content": base64.b64encode(content.encode()).decode(),
                "branch": branch,
            }
            if existing.status_code == 200:
                payload["sha"] = existing.json()["sha"]
            r = self._req("PUT", f"/contents/{path}", json=payload)
            if r.status_code not in (200, 201):
                raise GitHubError(f"cannot write {path}: HTTP {r.status_code}: {r.text[:200]}")

        r = self._req("POST", "/pulls", json={"title": title, "head": branch, "base": base, "body": body})
        if r.status_code == 201:
            return r.json()["html_url"]
        if r.status_code == 422 and "already exists" in r.text:
            prs = self._req("GET", "/pulls", params={"head": f"{self.repo.split('/')[0]}:{branch}", "state": "open"}).json()
            if prs:
                return prs[0]["html_url"]
        raise GitHubError(f"cannot open PR: HTTP {r.status_code}: {r.text[:300]}")
