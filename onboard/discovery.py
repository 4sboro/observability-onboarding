"""Find a service's resources in one account and region, for 1-Click and older resources alike.

Methods:
  tag     - Resource Groups Tagging API, e.g. service=payments-api (1-Click default)
  stack   - resources of a CloudFormation stack (older CDK/CloudFormation services)
  prefix  - AWS Resource Explorer free-text search (needs an index in the region)
  arns    - an explicit list
"""

from __future__ import annotations

import boto3

from .catalog import match_arn


def by_tag(sess: boto3.Session, key: str, value: str) -> list[str]:
    client = sess.client("resourcegroupstaggingapi")
    arns: list[str] = []
    for page in client.get_paginator("get_resources").paginate(TagFilters=[{"Key": key, "Values": [value]}]):
        arns.extend(r["ResourceARN"] for r in page["ResourceTagMappingList"])
    return arns


def by_stack(sess: boto3.Session, stack: str, resource_types: dict[str, dict], account_id: str) -> tuple[list[str], list[str]]:
    """Return (ARNs built for known types, 'Type physical_id' strings for unknown types)."""
    client = sess.client("cloudformation")
    by_cfn = {rt["cfn_type"]: rt for rt in resource_types.values() if rt.get("cfn_type")}
    arns, unknown = [], []
    for page in client.get_paginator("list_stack_resources").paginate(StackName=stack):
        for r in page["StackResourceSummaries"]:
            rt = by_cfn.get(r["ResourceType"])
            phys = r.get("PhysicalResourceId", "")
            if rt and rt.get("arn_from_physical"):
                arns.append(rt["arn_from_physical"].format(physical_id=phys, region=sess.region_name, account_id=account_id))
            else:
                unknown.append(f"{r['ResourceType']} {phys}")
    return arns, unknown


def by_prefix(sess: boto3.Session, prefix: str) -> list[str]:
    client = sess.client("resource-explorer-2")
    arns: list[str] = []
    for page in client.get_paginator("search").paginate(QueryString=prefix):
        arns.extend(r["Arn"] for r in page["Resources"] if prefix in r["Arn"])
    return arns


def classify(resource_types: dict[str, dict], arns: list[str]) -> tuple[list[dict], list[str]]:
    """Split ARNs into catalog matches and gaps (resource types the catalog does not cover yet)."""
    matched, unmatched = [], []
    for arn in sorted(set(arns)):
        hit = match_arn(resource_types, arn)
        if hit:
            matched.append({"arn": arn, "resource_type": hit[0]})
        else:
            unmatched.append(arn)
    return matched, unmatched
