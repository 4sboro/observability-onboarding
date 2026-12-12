"""onboard - command-line entry point.

  onboard check-connections            test AWS role per account, Datadog, GitHub, OpsGenie
  onboard validate-catalog             schema + cross-checks on every catalog record
  onboard verify-metrics               confirm every metric in the catalog exists in your Datadog
  onboard discover ...                 find a service's resources (1-Click or older) and write its record
  onboard check-data SERVICE           confirm Datadog has data for each of the service's resources
  onboard generate TEAM                write Terraform inputs for a team
  onboard backtest SERVICE             approximate 30-day breach count per monitor
  onboard open-pr TEAM                 generate and open a PR in the monitoring repo
  onboard wizard                       interactive: asks the 8 onboarding questions, then generates
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import aws, discovery
from .backtest import backtest_monitor
from .catalog import Catalog, instance_filter, match_arn, validate_catalog
from .config import load_config
from .datadog import Datadog
from .generator import build_monitors, render_team_files, write_team
from .github import GitHub
from .opsgenie import OpsGenie

PASS, FAIL, SKIP = "PASS", "FAIL", "SKIP"


def _print(status: str, system: str, detail: str) -> None:
    print(f"[{status}] {system:<28} {detail}")


def _datadog(cfg) -> Datadog:
    return Datadog(cfg.datadog_site, cfg.dd_api_key, cfg.dd_app_key)


# --- commands ---------------------------------------------------------------
def cmd_check_connections(args, cfg, catalog) -> int:
    failures = 0
    skip = set(args.skip or [])

    if "aws" in skip:
        _print(SKIP, "aws", "skipped")
    elif not cfg.accounts:
        _print(FAIL, "aws", "no accounts in config file")
        failures += 1
    else:
        for acct in cfg.accounts:
            for region in acct.regions:
                ok, msg = aws.check_account(cfg, acct, region)
                _print(PASS if ok else FAIL, f"aws {acct.name} {region}", msg)
                failures += not ok

    if "datadog" in skip:
        _print(SKIP, "datadog", "skipped")
    else:
        try:
            dd = _datadog(cfg)
            for check in (dd.validate_api_key, dd.check_read_access):
                ok, msg = check()
                _print(PASS if ok else FAIL, "datadog", msg)
                failures += not ok
        except Exception as exc:  # noqa: BLE001
            _print(FAIL, "datadog", str(exc))
            failures += 1

    if "github" in skip:
        _print(SKIP, "github", "skipped")
    else:
        try:
            ok, msg = GitHub(cfg.github_repo, cfg.github_token).check_access()
            _print(PASS if ok else FAIL, "github", msg)
            failures += not ok
        except Exception as exc:  # noqa: BLE001
            _print(FAIL, "github", str(exc))
            failures += 1

    if "opsgenie" in skip:
        _print(SKIP, "opsgenie", "skipped")
    else:
        try:
            og = OpsGenie(cfg.opsgenie_api_url, cfg.opsgenie_api_key)
            ok, msg = og.check_access()
            _print(PASS if ok else FAIL, "opsgenie", msg)
            failures += not ok
            if ok:
                for team in catalog.teams.values():
                    exists = og.team_exists(team["opsgenie_team"])
                    _print(PASS if exists else FAIL, f"opsgenie team {team['id']}",
                           f"'{team['opsgenie_team']}' {'exists' if exists else 'NOT FOUND'}")
                    failures += not exists
        except Exception as exc:  # noqa: BLE001
            _print(FAIL, "opsgenie", str(exc))
            failures += 1

    print(f"\n{failures} check(s) failed" if failures else "\nAll checks passed")
    return 1 if failures else 0


def cmd_validate_catalog(args, cfg, catalog) -> int:
    errors = validate_catalog(args.catalog)
    for e in errors:
        print(f"ERROR {e}")
    print(f"{len(errors)} error(s)" if errors else "Catalog valid")
    return 1 if errors else 0


def cmd_verify_metrics(args, cfg, catalog) -> int:
    dd = _datadog(cfg)
    missing = 0
    for name in sorted(catalog.all_metric_names()):
        ok = dd.metric_exists(name)
        _print(PASS if ok else FAIL, "metric", name + ("" if ok else "  <- not found in this Datadog org"))
        missing += not ok
    print(f"\n{missing} metric(s) not found - fix the catalog record before generating" if missing else "\nAll metrics found")
    return 1 if missing else 0


def cmd_discover(args, cfg, catalog) -> int:
    acct = cfg.account(args.account)
    sess = aws.session_for(cfg, acct, args.region)
    extra_unknown: list[str] = []
    if args.by == "tag":
        arns = discovery.by_tag(sess, args.tag_key, args.value)
        identifier = {"method": "tag", "key": args.tag_key, "value": args.value}
    elif args.by == "stack":
        arns, extra_unknown = discovery.by_stack(sess, args.value, catalog.resource_types, acct.id)
        identifier = {"method": "stack", "value": args.value}
    elif args.by == "prefix":
        arns = discovery.by_prefix(sess, args.value)
        identifier = {"method": "prefix", "value": args.value}
    else:
        arns = [a.strip() for a in args.value.split(",") if a.strip()]
        identifier = {"method": "arns", "value": arns}

    matched, unmatched = discovery.classify(catalog.resource_types, arns)
    unmatched += extra_unknown
    print(f"Found {len(arns) + len(extra_unknown)} resource(s): {len(matched)} covered by the catalog, {len(unmatched)} not covered\n")
    for m in matched:
        print(f"  [covered]  {m['resource_type']:<14} {m['arn']}")
    for u in unmatched:
        print(f"  [gap]      {'':<14} {u}")

    record = {
        "id": args.service_id,
        "team": args.team,
        "tier": args.tier,
        "env": args.env,
        "origin": "one_click" if args.one_click else "external",
        "service_type": args.one_click,
        "shadow_mode": True,
        "accounts": [{"account_id": acct.id, "region": args.region}],
        "identifier": identifier,
        "resources": matched,
        "unmatched": unmatched,
    }
    if args.write:
        path = Path(args.catalog) / "services" / f"{args.service_id}.yaml"
        if path.exists() and not args.force:
            print(f"\n{path} exists; use --force to overwrite")
            return 1
        header = f"# Written by onboard discover on {datetime.now(timezone.utc):%Y-%m-%d}. Review before committing.\n"
        path.write_text(header + yaml.safe_dump(record, sort_keys=False))
        print(f"\nWrote {path}")
    else:
        print("\n(dry run - add --write to save the service record)")
    if args.team not in catalog.teams:
        print(f"\nNote: team {args.team} has no record yet - create catalog/teams/{args.team}.yaml")
    return 0


def _load_service(catalog: Catalog, ref: str) -> dict:
    path = Path(ref)
    if path.exists():
        return yaml.safe_load(path.read_text())
    if ref in catalog.services:
        return catalog.services[ref]
    raise SystemExit(f"service {ref} not found (give an id or a path)")


def cmd_check_data(args, cfg, catalog) -> int:
    dd = _datadog(cfg)
    svc = _load_service(catalog, args.service)
    missing = 0
    for res in svc["resources"]:
        rt = catalog.resource_types[res["resource_type"]]
        _, groups = match_arn({rt["id"]: rt}, res["arn"])
        q = next(iter(rt["panels"][0]["queries"].values())).replace("$filter", instance_filter(rt, groups))
        ok = dd.has_data(q, minutes=args.minutes)
        _print(PASS if ok else FAIL, rt["id"], f"{res['arn']}" + ("" if ok else f"  <- no data in last {args.minutes} min"))
        missing += not ok
    if missing:
        print("\nNo data usually means the Datadog AWS integration is not collecting that namespace or account,"
              " or the instance_filter tag does not match how Datadog tags the resource.")
    return 1 if missing else 0


def cmd_generate(args, cfg, catalog) -> int:
    errors = validate_catalog(args.catalog)
    if errors:
        for e in errors:
            print(f"ERROR {e}")
        return 1
    if args.check_existing:
        dd = _datadog(cfg)
        for svc in catalog.services_for_team(args.team):
            others = [m for m in dd.monitors_with_tag(f"service:{svc['id']}") if "managed_by:onboard" not in m.get("tags", [])]
            for m in others:
                print(f"WARNING existing monitor not managed by onboard: [{m['id']}] {m['name']} - retire or import it to avoid duplicate pages")
    written = write_team(catalog, args.team, Path(args.terraform), cfg.runbook_base_url)
    for p in written:
        print(f"wrote {p}")
    return 0


def cmd_backtest(args, cfg, catalog) -> int:
    dd = _datadog(cfg)
    svc = _load_service(catalog, args.service)
    print(f"Approximate backtest over {args.days} days (long ranges are rolled up; short spikes may be hidden)\n")
    for mon in build_monitors(catalog, svc, cfg.runbook_base_url):
        r = backtest_monitor(dd, mon, args.days)
        if r["no_data"]:
            verdict = "NO DATA"
        elif r["breaching_points"] == 0:
            verdict = "quiet"
        else:
            share = r["breaching_points"] / r["points"]
            verdict = f"breached {r['breaching_points']}/{r['points']} points ({share:.0%})" + ("  <- likely noisy" if share > 0.05 else "")
        print(f"  {mon['name']}\n      {verdict}; range {r['min']} to {r['max']}")
    return 0


def cmd_open_pr(args, cfg, catalog) -> int:
    errors = validate_catalog(args.catalog)
    if errors:
        for e in errors:
            print(f"ERROR {e}")
        return 1
    team_root = f"terraform/teams/{args.team}"
    files = {f"{team_root}/{rel}": content for rel, content in render_team_files(catalog, args.team, cfg.runbook_base_url).items()}
    tmpl = Path(args.terraform) / "templates" / "team_root.tf"
    if not (Path(args.terraform) / "teams" / args.team / "main.tf").exists():
        files[f"{team_root}/main.tf"] = tmpl.read_text()
    for svc in catalog.services_for_team(args.team):
        src = Path(args.catalog) / "services" / f"{svc['id']}.yaml"
        if src.exists():
            files[f"catalog/services/{svc['id']}.yaml"] = src.read_text()
    team_file = Path(args.catalog) / "teams" / f"{args.team}.yaml"
    if team_file.exists():
        files[f"catalog/teams/{args.team}.yaml"] = team_file.read_text()

    branch = args.branch or f"onboard/{args.team}-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    body = (
        f"Generated by `onboard` for **{args.team}**.\n\n"
        f"Services: {', '.join(s['id'] for s in catalog.services_for_team(args.team)) or 'none'}\n\n"
        "CI posts `terraform plan` below. New services start in shadow mode (Slack only)."
    )
    url = GitHub(cfg.github_repo, cfg.github_token).open_pr(cfg.github_base_branch, branch, files, f"onboard: {args.team}", body)
    print(f"PR: {url}")
    return 0


def cmd_wizard(args, cfg, catalog) -> int:
    from .wizard import run

    try:
        return run(cfg, args.catalog, args.terraform)
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Nothing further was saved.")
        return 130


# --- parser -------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="onboard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default="config/onboard.yaml")
    p.add_argument("--catalog", default="catalog")
    p.add_argument("--terraform", default="terraform")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("check-connections", help="test every connection")
    s.add_argument("--skip", nargs="*", choices=["aws", "datadog", "github", "opsgenie"])
    s.set_defaults(func=cmd_check_connections)

    sub.add_parser("validate-catalog", help="validate catalog records").set_defaults(func=cmd_validate_catalog, needs_config=False)
    sub.add_parser("verify-metrics", help="check catalog metrics exist in Datadog").set_defaults(func=cmd_verify_metrics)

    s = sub.add_parser("discover", help="find a service's resources")
    s.add_argument("--service-id", required=True)
    s.add_argument("--team", required=True)
    s.add_argument("--env", required=True)
    s.add_argument("--tier", type=int, choices=[1, 2, 3], default=2)
    s.add_argument("--account", required=True)
    s.add_argument("--region", required=True)
    s.add_argument("--by", choices=["tag", "stack", "prefix", "arns"], default="tag")
    s.add_argument("--tag-key", default="service")
    s.add_argument("--value", required=True, help="tag value, stack name, name prefix, or comma-separated ARNs")
    s.add_argument("--one-click", metavar="WORKFLOW", help="1-Click workflow that built it (omit for older services)")
    s.add_argument("--write", action="store_true")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_discover)

    s = sub.add_parser("check-data", help="confirm Datadog data per resource")
    s.add_argument("service", help="service id or path to its YAML")
    s.add_argument("--minutes", type=int, default=60)
    s.set_defaults(func=cmd_check_data)

    s = sub.add_parser("generate", help="write Terraform inputs for a team")
    s.add_argument("team")
    s.add_argument("--check-existing", action="store_true", help="warn about monitors not managed by onboard")
    s.set_defaults(func=cmd_generate, needs_config=False)

    s = sub.add_parser("backtest", help="approximate breach count per monitor")
    s.add_argument("service", help="service id or path to its YAML")
    s.add_argument("--days", type=int, default=30)
    s.set_defaults(func=cmd_backtest)

    s = sub.add_parser("wizard", help="interactive onboarding (8 questions)")
    s.set_defaults(func=cmd_wizard)

    s = sub.add_parser("open-pr", help="generate and open a PR")
    s.add_argument("team")
    s.add_argument("--branch")
    s.set_defaults(func=cmd_open_pr)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "needs_config", True) or Path(args.config).exists():
        cfg = load_config(args.config)
    else:
        from .config import Config
        cfg = Config()
    catalog = Catalog.load(args.catalog)
    return args.func(args, cfg, catalog)


if __name__ == "__main__":
    sys.exit(main())
