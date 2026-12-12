"""Settings from config/onboard.yaml; secrets only from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Account:
    id: str
    name: str
    regions: list[str]
    role_arn: str | None = None


@dataclass
class Config:
    datadog_site: str = "datadoghq.com"
    github_repo: str | None = None
    github_base_branch: str = "main"
    opsgenie_api_url: str = "https://api.opsgenie.com"
    runbook_base_url: str = "https://wiki.example.com/runbooks"
    aws_role_name: str = "ObservabilityReadOnly"
    accounts: list[Account] = field(default_factory=list)

    # Secrets: never in the file.
    @property
    def dd_api_key(self) -> str | None:
        return os.environ.get("DD_API_KEY")

    @property
    def dd_app_key(self) -> str | None:
        return os.environ.get("DD_APP_KEY")

    @property
    def github_token(self) -> str | None:
        return os.environ.get("GITHUB_TOKEN")

    @property
    def opsgenie_api_key(self) -> str | None:
        return os.environ.get("OPSGENIE_API_KEY")

    def role_arn_for(self, account: Account) -> str:
        return account.role_arn or f"arn:aws:iam::{account.id}:role/{self.aws_role_name}"

    def account(self, account_id: str) -> Account:
        for acct in self.accounts:
            if acct.id == account_id:
                return acct
        raise KeyError(f"Account {account_id} is not in the config file")


def load_config(path: str | Path) -> Config:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy config/onboard.example.yaml to config/onboard.yaml and fill it in."
        )
    raw = yaml.safe_load(path.read_text()) or {}
    dd = raw.get("datadog", {})
    gh = raw.get("github", {})
    og = raw.get("opsgenie", {})
    aws = raw.get("aws", {})
    accounts = [
        Account(
            id=str(a["id"]),
            name=a.get("name", str(a["id"])),
            regions=list(a.get("regions", ["us-east-1"])),
            role_arn=a.get("role_arn"),
        )
        for a in aws.get("accounts", [])
    ]
    return Config(
        datadog_site=dd.get("site", "datadoghq.com"),
        github_repo=gh.get("repo"),
        github_base_branch=gh.get("base_branch", "main"),
        opsgenie_api_url=og.get("api_url", "https://api.opsgenie.com"),
        runbook_base_url=raw.get("runbook_base_url", "https://wiki.example.com/runbooks").rstrip("/"),
        aws_role_name=aws.get("role_name", "ObservabilityReadOnly"),
        accounts=accounts,
    )
