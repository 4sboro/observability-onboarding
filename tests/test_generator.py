import json
import shutil
from pathlib import Path

from onboard.backtest import split_monitor_query
from onboard.catalog import Catalog
from onboard.discovery import classify
from onboard.generator import build_dashboards, build_monitors, render_team_files, write_team

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog"
RUNBOOKS = "https://wiki.example.com/runbooks"


def _catalog():
    return Catalog.load(CATALOG)


def test_monitor_query_and_contract():
    cat = _catalog()
    mons = build_monitors(cat, cat.services["example-api"], RUNBOOKS)
    alb5xx = next(m for m in mons if m["key"].startswith("ALB-PAGE-001"))
    assert alb5xx["query"].startswith("sum(last_5m):(sum:aws.applicationelb.httpcode_elb_5xx{loadbalancer:app/example-api/")
    assert alb5xx["query"].endswith("> 0.05")
    assert alb5xx["critical"] == 0.05 and alb5xx["critical_recovery"] == 0.02
    assert alb5xx["priority"] == 1
    assert alb5xx["evaluation_delay"] == 900
    for tag in ("service:example-api", "team:team-example", "env:prod", "priority:p1", "managed_by:onboard"):
        assert tag in alb5xx["tags"]
    assert f"Runbook: {RUNBOOKS}/ALB-PAGE-001" in alb5xx["message"]


def test_shadow_mode_routes_everything_to_notify_handle():
    cat = _catalog()
    mons = build_monitors(cat, cat.services["example-api"], RUNBOOKS)  # example is in shadow mode
    assert all("@slack-example-alerts" in m["message"] for m in mons)
    assert not any("@opsgenie" in m["message"] for m in mons)


def test_live_mode_pages_p1_and_notifies_p3():
    cat = _catalog()
    svc = dict(cat.services["example-api"], shadow_mode=False)
    mons = {m["key"].rsplit("-", 1)[0]: m for m in build_monitors(cat, svc, RUNBOOKS)}
    assert "@opsgenie-example-team" in mons["ALB-PAGE-001"]["message"]
    assert "@slack-example-alerts" in mons["ECS-TICKET-001"]["message"]


def test_disabled_and_optional_rules():
    cat = _catalog()
    keys = {m["key"].rsplit("-", 1)[0] for m in build_monitors(cat, cat.services["example-api"], RUNBOOKS)}
    assert "ALB-TICKET-002" not in keys  # disabled in the service record
    assert "APIGW2-TICKET-001" not in keys  # default_on: false
    svc = dict(cat.services["example-api"], enabled_rules=["APIGW2-TICKET-001"])
    keys = {m["key"].rsplit("-", 1)[0] for m in build_monitors(cat, svc, RUNBOOKS)}
    assert "APIGW2-TICKET-001" in keys


def test_monitor_keys_are_unique_and_stable():
    cat = _catalog()
    a = build_monitors(cat, cat.services["example-api"], RUNBOOKS)
    b = build_monitors(cat, cat.services["example-api"], RUNBOOKS)
    assert [m["key"] for m in a] == [m["key"] for m in b]
    assert len({m["key"] for m in a}) == len(a)


def test_dashboards_place_panels_by_layer():
    cat = _catalog()
    dash = build_dashboards(cat, "team-example")
    assert set(dash) == {"BIZ", "L2", "L3"}
    l2_titles = [w["definition"]["title"] for g in dash["L2"]["widgets"] for w in g["definition"]["widgets"]]
    l3_titles = [w["definition"]["title"] for g in dash["L3"]["widgets"] for w in g["definition"]["widgets"]]
    assert any("5xx ratio" in t for t in l2_titles)
    assert any("Running vs desired" in t for t in l3_titles)
    assert not any("Running vs desired" in t for t in l2_titles)
    biz_groups = [w for w in dash["BIZ"]["widgets"] if w["definition"]["type"] == "group"]
    assert biz_groups[0]["definition"]["widgets"][0]["definition"]["title"] == "Orders per minute"


def test_render_is_deterministic():
    cat = _catalog()
    assert render_team_files(cat, "team-example", RUNBOOKS) == render_team_files(cat, "team-example", RUNBOOKS)


def test_write_team_creates_terraform_inputs(tmp_path):
    tf = tmp_path / "terraform"
    shutil.copytree(ROOT / "terraform" / "templates", tf / "templates")
    written = write_team(_catalog(), "team-example", tf, RUNBOOKS)
    team_dir = tf / "teams" / "team-example"
    assert (team_dir / "main.tf").exists()
    payload = json.loads((team_dir / "services" / "example-api.json").read_text())
    assert payload["service"] == "example-api" and payload["monitors"]
    for layer in ("BIZ", "L2", "L3"):
        assert (team_dir / "dashboards" / f"{layer}.json").exists()
    assert len(written) == 5


def test_classify_splits_covered_and_gaps():
    cat = _catalog()
    matched, unmatched = classify(
        cat.resource_types,
        [
            "arn:aws:ecs:us-east-1:111111111111:service/c/s",
            "arn:aws:sqs:us-east-1:111111111111:my-queue",
        ],
    )
    assert matched == [{"arn": "arn:aws:ecs:us-east-1:111111111111:service/c/s", "resource_type": "ecs_service"}]
    assert unmatched == ["arn:aws:sqs:us-east-1:111111111111:my-queue"]


def test_backtest_query_split():
    expr, cmp, thr = split_monitor_query("max(last_10m):min:aws.ecs.service.running{a:b} - max:aws.ecs.service.desired{a:b} < 0")
    assert expr == "min:aws.ecs.service.running{a:b} - max:aws.ecs.service.desired{a:b}"
    assert cmp == "<" and thr == 0.0
