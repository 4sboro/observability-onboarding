import shutil
from pathlib import Path

import yaml

from onboard.catalog import Catalog, instance_filter, match_arn, validate_catalog

CATALOG = Path(__file__).resolve().parent.parent / "catalog"


def test_shipped_catalog_is_valid():
    assert validate_catalog(CATALOG) == []


def test_invalid_record_is_rejected(tmp_path):
    root = tmp_path / "catalog"
    shutil.copytree(CATALOG, root)
    alb = root / "resource_types" / "alb.yaml"
    doc = yaml.safe_load(alb.read_text())
    doc["alerts"][0]["priority"] = "P9"
    alb.write_text(yaml.safe_dump(doc))
    errors = validate_catalog(root)
    assert any("priority" in e for e in errors)


def test_recovery_threshold_on_wrong_side_is_rejected(tmp_path):
    root = tmp_path / "catalog"
    shutil.copytree(CATALOG, root)
    alb = root / "resource_types" / "alb.yaml"
    doc = yaml.safe_load(alb.read_text())
    doc["alerts"][0]["recovery_threshold"] = 0.5  # threshold is 0.05 with '>'
    alb.write_text(yaml.safe_dump(doc))
    assert any("recovery_threshold" in e for e in validate_catalog(root))


def test_service_with_unknown_team_is_rejected(tmp_path):
    root = tmp_path / "catalog"
    shutil.copytree(CATALOG, root)
    svc = root / "services" / "example-api.yaml"
    doc = yaml.safe_load(svc.read_text())
    doc["team"] = "team-nobody"
    svc.write_text(yaml.safe_dump(doc))
    assert any("team-nobody" in e for e in validate_catalog(root))


def test_arn_matching_and_filters():
    cat = Catalog.load(CATALOG)
    cases = {
        "arn:aws:elasticloadbalancing:us-east-1:111111111111:loadbalancer/app/my-lb/50dc6c495c0c9188": (
            "alb",
            "loadbalancer:app/my-lb/50dc6c495c0c9188",
        ),
        "arn:aws:ecs:us-east-1:111111111111:service/shared/payments": ("ecs_service", "clustername:shared,servicename:payments"),
        "arn:aws:apigateway:us-east-1::/apis/a1b2c3": ("apigw_http", "apiid:a1b2c3"),
    }
    for arn, (rt_id, filt) in cases.items():
        hit = match_arn(cat.resource_types, arn)
        assert hit is not None, arn
        assert hit[0] == rt_id
        assert instance_filter(cat.resource_types[rt_id], hit[1]) == filt


def test_network_load_balancer_is_not_matched_as_alb():
    cat = Catalog.load(CATALOG)
    nlb = "arn:aws:elasticloadbalancing:us-east-1:111111111111:loadbalancer/net/my-nlb/abc123"
    assert match_arn(cat.resource_types, nlb) is None


def test_metric_names_are_extracted():
    names = Catalog.load(CATALOG).all_metric_names()
    assert "aws.applicationelb.request_count" in names
    assert "aws.ecs.service.running" in names
