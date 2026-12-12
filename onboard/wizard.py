"""Interactive onboarding: asks the eight questions, then generates and offers a PR.

    onboard wizard

The future web UI asks the same questions; this is the terminal version.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import aws, discovery
from .catalog import Catalog, validate_catalog
from .config import Config
from .generator import build_monitors, write_team

LINE = "-" * 64


# --- prompt helpers -----------------------------------------------------------
def _ask(prompt: str, default: str | None = None, pattern: str | None = None, hint: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        raw = input(f"  {prompt}{suffix}: ").strip()
        value = raw or (default or "")
        if not value:
            print("    A value is needed.")
            continue
        if pattern and not re.fullmatch(pattern, value):
            print(f"    Not valid. {hint}".rstrip())
            continue
        return value


def _yes(prompt: str, default: bool = True) -> bool:
    d = "Y/n" if default else "y/N"
    while True:
        raw = input(f"  {prompt} [{d}]: ").strip().lower()
        if not raw:
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        print("    Answer y or n.")


def _choose(prompt: str, options: list[tuple[str, str]], default: int = 1) -> str:
    print(f"  {prompt}")
    for i, (_, label) in enumerate(options, 1):
        print(f"    {i}. {label}")
    while True:
        raw = input(f"  Choose 1-{len(options)} [{default}]: ").strip()
        idx = int(raw) if raw.isdigit() else (default if not raw else 0)
        if 1 <= idx <= len(options):
            return options[idx - 1][0]
        print("    Pick one of the numbers above.")


def _step(n: int, title: str) -> None:
    print(f"\n{LINE}\nStep {n} of 8 - {title}\n{LINE}")


# --- steps --------------------------------------------------------------------
def step_team(catalog: Catalog, catalog_root: Path) -> str:
    _step(1, "Team")
    options = [(t, f"{catalog.teams[t]['name']} ({t})") for t in sorted(catalog.teams)]
    options.append(("__new__", "New team"))
    choice = _choose("Is this service owned by an existing team or a new one?", options)
    if choice != "__new__":
        return choice

    print("\n  New team. Its alerts route to the handles you give here.")
    slug = _ask("Team id, lowercase with dashes (team- is added)", pattern=r"[a-z0-9-]+", hint="Use a-z, 0-9 and -.")
    team_id = slug if slug.startswith("team-") else f"team-{slug}"
    name = _ask("Display name", default=slug.replace("-", " ").title())
    slack = _ask("Slack channel for alerts", default=f"#{slug}-alerts", pattern=r"#[a-z0-9-_]+", hint="Start with #.")
    opsgenie = input("  OpsGenie team name (leave blank if you have no OpsGenie yet): ").strip()
    notify = _ask("Datadog handle for Slack notifications", default=f"@slack-{slack.lstrip('#')}", pattern=r"@\S+")
    page_default = f"@opsgenie-{slug}" if opsgenie else notify
    page = _ask("Datadog handle for P1/P2 pages", default=page_default, pattern=r"@\S+")
    record = {
        "id": team_id,
        "name": name,
        "opsgenie_team": opsgenie or "none",
        "slack_channel": slack,
        "datadog_handles": {"page": page, "notify": notify},
    }
    path = catalog_root / "teams" / f"{team_id}.yaml"
    path.write_text(yaml.safe_dump(record, sort_keys=False))
    print(f"\n  Saved {path}. The PR will create this team's Business Ops, L2 and L3 dashboards.")
    return team_id


def step_service(catalog: Catalog, team_id: str) -> tuple[dict | None, dict]:
    """Return (existing record or None, answers for a new one)."""
    _step(2, "Service")
    existing = catalog.services_for_team(team_id)
    if existing:
        options = [(s["id"], f"{s['id']} ({s['env']})") for s in existing] + [("__new__", "New service")]
        choice = _choose("Is this an existing service or a new one?", options, default=len(options))
        if choice != "__new__":
            svc = catalog.services[choice]
            print(f"  Loaded {choice}: {len(svc['resources'])} resources already recorded.")
            return svc, {}
    sid = _ask("Service id, lowercase with dashes", pattern=r"[a-z0-9-]+", hint="Use a-z, 0-9 and -.")
    if sid in catalog.services:
        print(f"  Note: {sid} already exists for team {catalog.services[sid]['team']}; it will be overwritten.")
    env = _ask("Environment", default="prod", pattern=r"[a-z0-9-]+")
    tier = int(_choose("Tier", [("1", "1 - critical, user-facing"), ("2", "2 - important"), ("3", "3 - internal or best effort")], 2))
    return None, {"id": sid, "env": env, "tier": tier}


def step_origin(catalog: Catalog) -> str | None:
    _step(3, "Built with 1-Click?")
    if not _yes("Was this service built with a 1-Click workflow?", default=True):
        print("  OK - nothing is assumed. Discovery will find what is there.")
        return None
    workflows = sorted({w for rt in catalog.resource_types.values() for w in rt.get("created_by", [])})
    options = [(w, w) for w in workflows] + [("__other__", "Other (type it)")]
    choice = _choose("Which workflow?", options)
    return _ask("Workflow name", pattern=r"[a-z0-9-]+") if choice == "__other__" else choice


def step_account(cfg: Config) -> tuple[str, str]:
    _step(4, "Account and region")
    if not cfg.accounts:
        raise SystemExit("No AWS accounts in config/onboard.yaml - add one under aws.accounts.")
    acct = _choose("Which AWS account?", [(a.id, f"{a.name} ({a.id})") for a in cfg.accounts])
    regions = cfg.account(acct).regions
    region = regions[0] if len(regions) == 1 else _choose("Which region?", [(r, r) for r in regions])
    print(f"  Using {acct} / {region}")
    return acct, region


def step_identify(cfg: Config, catalog: Catalog, account_id: str, region: str, service_id: str, one_click: str | None) -> tuple[dict, list[dict], list[str]]:
    _step(5, "Find the resources")
    while True:
        method = _choose(
            "How do we find this service's resources?",
            [
                ("tag", "By tag (1-Click services carry service=<id>)"),
                ("stack", "By CloudFormation / CDK stack name"),
                ("prefix", "By name prefix (needs AWS Resource Explorer)"),
                ("arns", "By a list of ARNs"),
            ],
            default=1 if one_click else 2,
        )
        try:
            unknown: list[str] = []
            if method == "arns":
                raw = _ask("ARNs, comma-separated")
                arns = [a.strip() for a in raw.split(",") if a.strip()]
                identifier = {"method": "arns", "value": arns}
            else:
                sess = aws.session_for(cfg, cfg.account(account_id), region)
                if method == "tag":
                    key = _ask("Tag key", default="service")
                    value = _ask("Tag value", default=service_id)
                    arns = discovery.by_tag(sess, key, value)
                    identifier = {"method": "tag", "key": key, "value": value}
                elif method == "stack":
                    value = _ask("Stack name")
                    arns, unknown = discovery.by_stack(sess, value, catalog.resource_types, account_id)
                    identifier = {"method": "stack", "value": value}
                else:
                    value = _ask("Name prefix")
                    arns = discovery.by_prefix(sess, value)
                    identifier = {"method": "prefix", "value": value}
        except Exception as exc:  # noqa: BLE001
            print(f"\n  Discovery failed: {type(exc).__name__}: {exc}")
            if _yes("Try another way?"):
                continue
            raise SystemExit(1)

        matched, unmatched = discovery.classify(catalog.resource_types, arns)
        unmatched += unknown
        print(f"\n  Found {len(matched) + len(unmatched)} resource(s):")
        for m in matched:
            print(f"    [covered] {m['resource_type']:<12} {m['arn']}")
        for u in unmatched:
            print(f"    [gap]     {'':<12} {u}")
        if not matched:
            print("\n  None of these are covered by the catalog yet, so there is nothing to monitor.")
            if _yes("Try another way?"):
                continue
            raise SystemExit(1)
        if unmatched:
            print(f"\n  {len(unmatched)} gap(s): resource types to add to the catalog next.")
        return identifier, matched, unmatched


def step_review(catalog: Catalog, resources: list[dict], previous: dict | None) -> tuple[list[dict], list[str]]:
    _step(6, "Review alerts")
    seen_types = sorted({r["resource_type"] for r in resources})
    disabled = {r["id"]: r["reason"] for r in (previous or {}).get("disabled_rules", [])}
    enabled = set((previous or {}).get("enabled_rules", []))
    optional: list[str] = []
    for rt_id in seen_types:
        rt = catalog.resource_types[rt_id]
        count = sum(1 for r in resources if r["resource_type"] == rt_id)
        print(f"\n  {rt['name']} (x{count})")
        for a in rt["alerts"]:
            if a["default_on"]:
                mark = "[ ]" if a["id"] in disabled else "[x]"
            else:
                mark = "[x]" if a["id"] in enabled else "[ ]"
                optional.append(a["id"])
            note = "" if a["default_on"] else "  (optional)"
            print(f"    {mark} {a['id']:<18} {a['priority']}  {a['name']}{note}")

    raw = input("\n  Turn OFF any default alerts? IDs comma-separated, or Enter for none: ").strip()
    for rid in [x.strip().upper() for x in raw.split(",") if x.strip()]:
        if not any(a["id"] == rid for t in seen_types for a in catalog.resource_types[t]["alerts"]):
            print(f"    {rid} is not one of the alerts above - skipped.")
            continue
        prio = next(a["priority"] for t in seen_types for a in catalog.resource_types[t]["alerts"] if a["id"] == rid)
        if prio == "P1":
            print(f"    {rid} is a P1. Reviewers will see your reason.")
        disabled[rid] = _ask(f"Reason for turning off {rid} (10+ characters)", pattern=r".{10,}", hint="At least 10 characters.")

    if optional:
        raw = input(f"  Turn ON optional alerts ({', '.join(optional)})? IDs comma-separated, or Enter for none: ").strip()
        enabled |= {x.strip().upper() for x in raw.split(",") if x.strip().upper() in optional}

    return [{"id": k, "reason": v} for k, v in sorted(disabled.items())], sorted(enabled)


def step_tags(service: dict) -> None:
    _step(7, "Tag backfill")
    if service["identifier"]["method"] == "tag" and service["identifier"].get("key") == "service":
        print("  Resources were found by the service tag - nothing to backfill.")
        return
    print("  These resources were not found by the standard tags, so next time discovery")
    print("  needs the same method again. Adding service, team and env tags fixes that.")
    if not _yes("Show the command to add the tags?", default=True):
        return
    arns = " ".join(r["arn"] for r in service["resources"])
    print("\n  Run with an AWS role that can tag resources (the onboard role is read-only):\n")
    print(f"    aws resourcegroupstaggingapi tag-resources --region {service['accounts'][0]['region']} \\")
    print(f"      --resource-arn-list {arns} \\")
    print(f"      --tags service={service['id']},team={service['team']},env={service['env']}")


def step_preview(cfg: Config, catalog: Catalog, service: dict) -> None:
    _step(8, "Preview")
    monitors = build_monitors(catalog, service, cfg.runbook_base_url)
    by_prio = Counter(f"P{m['priority']}" for m in monitors)
    print(f"  {len(monitors)} monitors: " + ", ".join(f"{by_prio[p]} x {p}" for p in ("P1", "P2", "P3") if by_prio[p]))
    layers: Counter = Counter()
    for res in service["resources"]:
        for panel in catalog.resource_types[res["resource_type"]]["panels"]:
            layers[panel["layer"]] += 1
    layers["BIZ"] += len(service.get("business_panels", []))
    print(f"  Dashboard panels: Business Ops {layers['BIZ']}, L2 App {layers['L2']}, L3 Infra {layers['L3']}")
    print("  Routing: " + ("shadow mode - every alert goes to Slack only" if service.get("shadow_mode") else "P1/P2 page, P3 notify"))
    for m in monitors:
        print(f"    {m['name']}")

    if cfg.dd_api_key and cfg.dd_app_key and _yes("\n  Run the 30-day backtest now? (takes a few seconds per monitor)", default=False):
        from .backtest import backtest_monitor
        from .datadog import Datadog

        dd = Datadog(cfg.datadog_site, cfg.dd_api_key, cfg.dd_app_key)
        for m in monitors:
            try:
                r = backtest_monitor(dd, m)
                verdict = "NO DATA" if r["no_data"] else f"breached {r['breaching_points']}/{r['points']} points"
            except Exception as exc:  # noqa: BLE001
                verdict = f"error: {exc}"
            print(f"    {verdict:<28} {m['name']}")


# --- entry point ----------------------------------------------------------------
def run(cfg: Config, catalog_root: str, terraform_root: str) -> int:
    root = Path(catalog_root)
    print("\nOnboard a service - 8 questions, then a preview. Ctrl+C to stop at any time.")
    catalog = Catalog.load(root)

    team_id = step_team(catalog, root)
    catalog = Catalog.load(root)
    previous, answers = step_service(catalog, team_id)

    if previous:
        service = dict(previous)
        if _yes("Re-discover its resources?", default=False):
            one_click = step_origin(catalog)
            acct, region = step_account(cfg)
            identifier, matched, unmatched = step_identify(cfg, catalog, acct, region, service["id"], one_click)
            service.update(
                origin="one_click" if one_click else "external", service_type=one_click,
                accounts=[{"account_id": acct, "region": region}], identifier=identifier,
                resources=matched, unmatched=unmatched,
            )
    else:
        one_click = step_origin(catalog)
        acct, region = step_account(cfg)
        identifier, matched, unmatched = step_identify(cfg, catalog, acct, region, answers["id"], one_click)
        service = {
            "id": answers["id"], "team": team_id, "tier": answers["tier"], "env": answers["env"],
            "origin": "one_click" if one_click else "external", "service_type": one_click,
            "shadow_mode": True, "accounts": [{"account_id": acct, "region": region}],
            "identifier": identifier, "resources": matched, "unmatched": unmatched,
        }

    disabled, enabled = step_review(catalog, service["resources"], previous)
    service["disabled_rules"] = disabled
    service["enabled_rules"] = enabled
    for key in ("disabled_rules", "enabled_rules", "unmatched"):
        if not service.get(key):
            service.pop(key, None)
    step_tags(service)
    step_preview(cfg, catalog, service)

    print(f"\n{LINE}")
    if not _yes("Save and generate the Terraform files?", default=True):
        print("Nothing saved.")
        return 0
    path = root / "services" / f"{service['id']}.yaml"
    header = f"# Written by onboard wizard on {datetime.now(timezone.utc):%Y-%m-%d}.\n"
    path.write_text(header + yaml.safe_dump(service, sort_keys=False))
    errors = validate_catalog(root)
    if errors:
        print("Catalog check failed - fix these, then run `onboard generate`:")
        for e in errors:
            print(f"  {e}")
        return 1
    for p in write_team(Catalog.load(root), team_id, Path(terraform_root), cfg.runbook_base_url):
        print(f"  wrote {p}")

    if os.environ.get("GITHUB_TOKEN") and cfg.github_repo and _yes("Open the PR now?", default=True):
        from .cli import cmd_open_pr
        import argparse

        return cmd_open_pr(argparse.Namespace(team=team_id, branch=None, catalog=catalog_root, terraform=terraform_root), cfg, Catalog.load(root))
    print(f"\nDone. Review with `git diff`, then run `onboard open-pr {team_id}` when ready.")
    return 0
