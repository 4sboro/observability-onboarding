"""AWS access through the read-only role in each account."""

from __future__ import annotations

import boto3

from .config import Account, Config


def session_for(cfg: Config, account: Account, region: str) -> boto3.Session:
    """Assume the ObservabilityReadOnly role in the account, from the caller's credentials."""
    sts = boto3.client("sts")
    creds = sts.assume_role(
        RoleArn=cfg.role_arn_for(account),
        RoleSessionName="onboard-readonly",
        DurationSeconds=3600,
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=creds["AccessKeyId"],
        aws_secret_access_key=creds["SecretAccessKey"],
        aws_session_token=creds["SessionToken"],
        region_name=region,
    )


def check_account(cfg: Config, account: Account, region: str) -> tuple[bool, str]:
    """Assume the role, confirm identity, and make one call per discovery API."""
    try:
        sess = session_for(cfg, account, region)
        ident = sess.client("sts").get_caller_identity()
        if ident["Account"] != account.id:
            return False, f"assumed role is in account {ident['Account']}, expected {account.id}"
        sess.client("resourcegroupstaggingapi").get_resources(ResourcesPerPage=1)
        sess.client("cloudformation").list_stacks(StackStatusFilter=["CREATE_COMPLETE"])
        return True, f"role OK ({ident['Arn']}); tagging and CloudFormation reads OK"
    except Exception as exc:  # noqa: BLE001 - report any failure as a failed check
        return False, f"{type(exc).__name__}: {exc}"
