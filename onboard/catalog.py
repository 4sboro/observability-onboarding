"""Load and validate the catalog: resource types, teams, services, dashboard layers."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

KINDS = {
    # kind: (folder, schema file)
    "resource_type": ("resource_types", "resource_type.schema.json"),
    "team": ("teams", "team.schema.json"),
    "service": ("services", "service.schema.json"),
    "dashboard_layer": ("dashboard_layers", "dashboard_layer.schema.json"),
}

# Metric names referenced in expressions and panel queries, e.g. aws.ecs.service.running{...}
METRIC_RE = re.compile(r"[a-z]+:([a-z0-9_]+(?:\.[a-z0-9_]+)+)\{")


class CatalogError(Exception):
    pass


@dataclass
class Catalog:
    root: Path
    resource_types: dict[str, dict]
    teams: dict[str, dict]
    services: dict[str, dict]
    layers: dict[str, dict]

    @classmethod
    def load(cls, root: str | Path) -> "Catalog":
        root = Path(root)
        data = {kind: _load_dir(root / folder) for kind, (folder, _) in KINDS.items()}
        return cls(
            root=root,
            resource_types={k: v for k, (_, v) in data["resource_type"].items()},
            teams={k: v for k, (_, v) in data["team"].items()},
            services={k: v for k, (_, v) in data["service"].items()},
            layers={k: v for k, (_, v) in data["dashboard_layer"].items()},
        )

    def services_for_team(self, team_id: str) -> list[dict]:
        return sorted((s for s in self.services.values() if s["team"] == team_id), key=lambda s: s["id"])

    def all_metric_names(self) -> set[str]:
        names: set[str] = set()
        for rt in self.resource_types.values():
            for alert in rt["alerts"]:
                names.update(METRIC_RE.findall(alert["expression"]))
            for panel in rt["panels"]:
                for q in panel["queries"].values():
                    names.update(METRIC_RE.findall(q))
        return names


def _load_dir(path: Path) -> dict[str, tuple[Path, dict]]:
    """Return {record id: (file, data)} for every YAML file in a folder."""
    out: dict[str, tuple[Path, dict]] = {}
    if not path.exists():
        return out
    for f in sorted(path.glob("*.y*ml")):
        doc = yaml.safe_load(f.read_text())
        if not isinstance(doc, dict) or "id" not in doc:
            raise CatalogError(f"{f}: not a record (expected a mapping with an 'id')")
        if doc["id"] in out:
            raise CatalogError(f"{f}: duplicate id {doc['id']} (also in {out[doc['id']][0]})")
        out[doc["id"]] = (f, doc)
    return out


def load_schema(root: Path, kind: str) -> dict:
    return json.loads((root / "schemas" / KINDS[kind][1]).read_text())


def validate_catalog(root: str | Path) -> list[str]:
    """Return a list of human-readable errors. Empty list = valid."""
    root = Path(root)
    errors: list[str] = []
    records: dict[str, dict[str, tuple[Path, dict]]] = {}

    # 1. Schema checks per record.
    for kind, (folder, _) in KINDS.items():
        try:
            records[kind] = _load_dir(root / folder)
        except CatalogError as exc:
            errors.append(str(exc))
            records[kind] = {}
            continue
        validator = Draft202012Validator(load_schema(root, kind))
        for rec_id, (f, doc) in records[kind].items():
            for err in sorted(validator.iter_errors(doc), key=lambda e: list(e.path)):
                loc = "/".join(str(p) for p in err.path) or "(root)"
                errors.append(f"{f.relative_to(root)}: {loc}: {err.message}")

    if errors:
        return errors  # Cross-checks assume schema-valid records.

    rts = {k: v for k, (_, v) in records["resource_type"].items()}
    teams = {k: v for k, (_, v) in records["team"].items()}
    all_rule_ids: dict[str, str] = {}

    # 2. Resource type cross-checks.
    for rt_id, (f, rt) in records["resource_type"].items():
        rel = f.relative_to(root)
        try:
            pattern = re.compile(rt["arn_pattern"])
        except re.error as exc:
            errors.append(f"{rel}: arn_pattern does not compile: {exc}")
            continue
        groups = set(pattern.groupindex)
        needed = set(re.findall(r"\{(\w+)\}", rt["datadog"]["instance_filter"]))
        if not needed <= groups:
            errors.append(f"{rel}: instance_filter uses {sorted(needed - groups)} not captured by arn_pattern")
        for item in rt["alerts"] + rt["panels"]:
            if item["id"] in all_rule_ids:
                errors.append(f"{rel}: id {item['id']} also used in {all_rule_ids[item['id']]}")
            all_rule_ids[item["id"]] = str(rel)
        for alert in rt["alerts"]:
            if "$filter" not in alert["expression"]:
                errors.append(f"{rel}: {alert['id']}: expression has no $filter, it would match every resource")
            rec = alert.get("recovery_threshold")
            if rec is not None:
                above = alert["comparator"] in (">", ">=")
                if (above and rec >= alert["threshold"]) or (not above and rec <= alert["threshold"]):
                    errors.append(
                        f"{rel}: {alert['id']}: recovery_threshold {rec} must be on the healthy side of threshold {alert['threshold']}"
                    )
        for panel in rt["panels"]:
            for name, q in panel["queries"].items():
                if "$filter" not in q:
                    errors.append(f"{rel}: {panel['id']}: query '{name}' has no $filter")

    # 3. Service cross-checks.
    for svc_id, (f, svc) in records["service"].items():
        rel = f.relative_to(root)
        if svc["team"] not in teams:
            errors.append(f"{rel}: team {svc['team']} has no record in teams/")
        if svc["origin"] == "one_click" and not svc.get("service_type"):
            errors.append(f"{rel}: origin is one_click but service_type is empty")
        for res in svc["resources"]:
            rt = rts.get(res["resource_type"])
            if rt is None:
                errors.append(f"{rel}: resource_type {res['resource_type']} not in the catalog")
            elif not re.match(rt["arn_pattern"], res["arn"]):
                errors.append(f"{rel}: {res['arn']} does not match arn_pattern of {res['resource_type']}")
        for rule in svc.get("disabled_rules", []) + [{"id": r} for r in svc.get("enabled_rules", [])]:
            if rule["id"] not in all_rule_ids:
                errors.append(f"{rel}: rule {rule['id']} does not exist in the catalog")

    return errors


def match_arn(resource_types: dict[str, dict], arn: str) -> tuple[str, dict[str, str]] | None:
    """Return (resource_type id, named groups) for the first type whose arn_pattern matches."""
    for rt_id, rt in resource_types.items():
        m = re.match(rt["arn_pattern"], arn)
        if m:
            return rt_id, m.groupdict()
    return None


def instance_filter(rt: dict, groups: dict[str, str]) -> str:
    return rt["datadog"]["instance_filter"].format(**groups)
