import shutil
from pathlib import Path

import yaml

from onboard.config import Account, Config
from onboard.wizard import run

ROOT = Path(__file__).resolve().parent.parent


def test_wizard_new_team_and_service_by_arns(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "catalog", tmp_path / "catalog")
    for f in (tmp_path / "catalog" / "teams").glob("*.yaml"):
        if f.stem != "team-example":
            f.unlink()
    for f in (tmp_path / "catalog" / "services").glob("*.yaml"):
        if f.stem != "example-api":
            f.unlink()
    shutil.copytree(ROOT / "terraform" / "templates", tmp_path / "terraform" / "templates")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("DD_API_KEY", raising=False)

    answers = iter([
        "2", "payments", "", "", "", "", "",           # step 1: new team, defaults
        "orders-api", "", "1",                        # step 2: service id, env, tier 1
        "n",                                          # step 3: not 1-Click
        "",                                           # step 4: only account
        "4", "arn:aws:ecs:us-east-1:111111111111:service/c1/orders-api",  # step 5: by ARN
        "",                                           # step 6: keep defaults
        "n",                                          # step 7: no tag command
        "",                                           # save and generate
    ])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))

    cfg = Config(accounts=[Account(id="111111111111", name="main", regions=["us-east-1"])])
    assert run(cfg, str(tmp_path / "catalog"), str(tmp_path / "terraform")) == 0

    team = yaml.safe_load((tmp_path / "catalog/teams/team-payments.yaml").read_text())
    assert team["datadog_handles"]["page"] == "@slack-payments-alerts"  # no OpsGenie yet
    svc = yaml.safe_load((tmp_path / "catalog/services/orders-api.yaml").read_text())
    assert svc["origin"] == "external" and svc["tier"] == 1 and svc["shadow_mode"] is True
    assert (tmp_path / "terraform/teams/team-payments/services/orders-api.json").exists()
    assert (tmp_path / "terraform/teams/team-payments/dashboards/L3.json").exists()
