"""Turn catalog records + a team's services into Terraform input files.

Output per team, under terraform/teams/<team>/:
  main.tf                  copied once from terraform/templates/team_root.tf
  services/<service>.json  monitors for one service (read by the HCL module)
  dashboards/<LAYER>.json  Datadog dashboard JSON for BIZ, L2 and L3

The same input always produces byte-identical output, so PR diffs show only real changes.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from .catalog import Catalog, instance_filter, match_arn

LAYERS = ("BIZ", "L2", "L3")
PRIORITY_NUM = {"P1": 1, "P2": 2, "P3": 3, "P4": 4}


def resource_label(arn: str) -> str:
    """Short readable name: last two path parts of the ARN resource."""
    tail = arn.split(":", 5)[-1]
    parts = [p for p in tail.split("/") if p]
    return "/".join(parts[-2:]) if len(parts) > 1 else parts[-1]


def resource_key(arn: str) -> str:
    return hashlib.sha1(arn.encode()).hexdigest()[:8]


def render_query(alert: dict, filt: str) -> str:
    expr = alert["expression"].replace("$filter", filt)
    return f"{alert['time_aggregation']}(last_{alert['window']}):{expr} {alert['comparator']} {alert['threshold']}"


def notification_handle(priority: str, team: dict, shadow: bool) -> str | None:
    handles = team["datadog_handles"]
    if shadow:
        return handles["notify"]
    if priority in ("P1", "P2"):
        return handles["page"]
    if priority == "P3":
        return handles.get("ticket", handles["notify"])
    return None  # P4: dashboard only


def active_alerts(rt: dict, service: dict) -> list[dict]:
    disabled = {r["id"] for r in service.get("disabled_rules", [])}
    enabled = set(service.get("enabled_rules", []))
    out = []
    for alert in rt["alerts"]:
        if alert["id"] in disabled:
            continue
        if not alert["default_on"] and alert["id"] not in enabled:
            continue
        if alert["priority"] == "P4":
            continue  # P4 is a dashboard panel, never a monitor
        out.append(alert)
    return out


def build_monitors(catalog: Catalog, service: dict, runbook_base_url: str) -> list[dict]:
    team = catalog.teams[service["team"]]
    shadow = bool(service.get("shadow_mode", False))
    monitors = []
    for res in sorted(service["resources"], key=lambda r: r["arn"]):
        rt = catalog.resource_types[res["resource_type"]]
        hit = match_arn({rt["id"]: rt}, res["arn"])
        if hit is None:
            raise ValueError(f"{res['arn']} does not match {rt['id']}")
        filt = instance_filter(rt, hit[1])
        label = resource_label(res["arn"])
        for alert in active_alerts(rt, service):
            handle = notification_handle(alert["priority"], team, shadow)
            runbook = f"{runbook_base_url}/{alert.get('runbook', alert['id'])}"
            lines = [
                f"{alert['summary']}.",
                "",
                f"Service: {service['id']} | Team: {team['name']} | Env: {service['env']} | Priority: {alert['priority']}",
                f"Resource: {res['arn']}",
                f"Runbook: {runbook}",
            ]
            if shadow:
                lines.append("Shadow mode: this alert notifies Slack only until it is promoted.")
            if handle:
                lines += ["", handle]
            tags = [
                f"service:{service['id']}",
                f"team:{service['team']}",
                f"env:{service['env']}",
                f"priority:{alert['priority'].lower()}",
                f"rule_id:{alert['id'].lower()}",
                f"layer:{alert['layer'].lower()}",
                f"resource_type:{rt['id']}",
                "managed_by:onboard",
            ]
            if shadow:
                tags.append("shadow_mode:true")
            monitors.append(
                {
                    "key": f"{alert['id']}-{resource_key(res['arn'])}",
                    "name": f"[{alert['priority']}] {service['id']} - {rt['name']} {label}: {alert['name']}",
                    "query": render_query(alert, filt),
                    "message": "\n".join(lines),
                    "priority": PRIORITY_NUM[alert["priority"]],
                    "layer": alert["layer"],
                    "tags": tags,
                    "critical": alert["threshold"],
                    "critical_recovery": alert.get("recovery_threshold"),
                    "evaluation_delay": rt["datadog"].get("evaluation_delay", 0),
                    "notify_no_data": alert.get("notify_no_data", False),
                }
            )
    return monitors


def _timeseries(title: str, panel: dict, filt: str) -> dict:
    return {
        "definition": {
            "type": "timeseries",
            "title": title,
            "show_legend": True,
            "requests": [
                {
                    "response_format": "timeseries",
                    "display_type": "line",
                    "queries": [
                        {"data_source": "metrics", "name": name, "query": q.replace("$filter", filt)}
                        for name, q in panel["queries"].items()
                    ],
                    "formulas": [
                        {k: v for k, v in (("formula", f["formula"]), ("alias", f.get("alias"))) if v}
                        for f in panel["formulas"]
                    ],
                }
            ],
        }
    }


def build_dashboards(catalog: Catalog, team_id: str) -> dict[str, dict]:
    team = catalog.teams[team_id]
    services = catalog.services_for_team(team_id)
    out = {}
    for layer in LAYERS:
        meta = catalog.layers[layer]
        groups = []
        if layer == "BIZ":
            groups.append(
                {
                    "definition": {
                        "type": "note",
                        "content": "Business KPIs come from custom metrics the team emits. "
                        "Add them to the service record under business_panels.",
                        "background_color": "yellow",
                        "show_tick": False,
                    }
                }
            )
        for svc in services:
            widgets = []
            if layer == "BIZ":
                for bp in svc.get("business_panels", []):
                    widgets.append(
                        _timeseries(
                            bp["title"],
                            {"queries": {"q": bp["query"]}, "formulas": [{"formula": "q", "alias": bp["title"]}]},
                            "",
                        )
                    )
            else:
                for res in sorted(svc["resources"], key=lambda r: r["arn"]):
                    rt = catalog.resource_types[res["resource_type"]]
                    hit = match_arn({rt["id"]: rt}, res["arn"])
                    filt = instance_filter(rt, hit[1])
                    for panel in rt["panels"]:
                        if panel["layer"] == layer:
                            title = f"{rt['name']} {resource_label(res['arn'])}: {panel['title']}"
                            widgets.append(_timeseries(title, panel, filt))
            if widgets:
                groups.append(
                    {
                        "definition": {
                            "type": "group",
                            "title": f"{svc['id']} ({svc['env']})",
                            "layout_type": "ordered",
                            "widgets": widgets,
                        }
                    }
                )
        out[layer] = {
            "title": meta["title_template"].format(team_name=team["name"]),
            "description": meta["description"],
            "layout_type": "ordered",
            "widgets": groups,
        }
    return out


def _dump(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def render_team_files(catalog: Catalog, team_id: str, runbook_base_url: str) -> dict[str, str]:
    """Return {relative path under terraform/teams/<team>/: file content} for the team."""
    if team_id not in catalog.teams:
        raise KeyError(f"team {team_id} has no record in catalog/teams/")
    files: dict[str, str] = {}
    for svc in catalog.services_for_team(team_id):
        payload = {
            "service": svc["id"],
            "team": team_id,
            "env": svc["env"],
            "monitors": build_monitors(catalog, svc, runbook_base_url),
        }
        files[f"services/{svc['id']}.json"] = _dump(payload)
    for layer, dash in build_dashboards(catalog, team_id).items():
        files[f"dashboards/{layer}.json"] = _dump(dash)
    return files


def write_team(catalog: Catalog, team_id: str, terraform_root: Path, runbook_base_url: str) -> list[Path]:
    team_dir = terraform_root / "teams" / team_id
    written = []
    main_tf = team_dir / "main.tf"
    if not main_tf.exists():
        team_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(terraform_root / "templates" / "team_root.tf", main_tf)
        written.append(main_tf)
    # Remove generated files for services that no longer exist.
    for stale in (team_dir / "services").glob("*.json") if (team_dir / "services").exists() else []:
        stale.unlink()
    for rel, content in render_team_files(catalog, team_id, runbook_base_url).items():
        path = team_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        written.append(path)
    return written
