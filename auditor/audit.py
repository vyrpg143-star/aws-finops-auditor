"""Runs every check in every region and builds the report."""
import logging
from dataclasses import asdict
from datetime import UTC, datetime

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from auditor.actions import apply, error_code
from auditor.checks import Scanner

log = logging.getLogger("auditor")


def assume_role(session, role_arn, external_id=None):
    """Return a session for another role, using short-lived keys from STS."""
    extra = {"ExternalId": external_id} if external_id else {}
    keys = session.client("sts").assume_role(
        RoleArn=role_arn, RoleSessionName="finops-auditor", **extra
    )["Credentials"]
    return boto3.Session(
        aws_access_key_id=keys["AccessKeyId"],
        aws_secret_access_key=keys["SecretAccessKey"],
        aws_session_token=keys["SessionToken"],
        region_name=session.region_name,
    )


def account_id(session):
    return session.client("sts").get_caller_identity()["Account"]


def enabled_regions(session):
    client = session.client("ec2", region_name=session.region_name or "us-east-1")
    return sorted(r["RegionName"] for r in client.describe_regions()["Regions"])


def run(session, account, regions, settings, apply_changes=False, stop=False, max_changes=10, now=None):
    now = now or datetime.now(UTC)
    findings, errors = [], []
    for region in regions:
        log.info("Scanning %s", region)
        scanner = Scanner(session, account, region, settings, now)
        for check in Scanner.CHECKS:
            # One blocked check must not hide the results of the others.
            try:
                findings += check(scanner)
            except (ClientError, BotoCoreError) as exc:
                log.error("%s failed in %s: %s", check.__name__, region, exc)
                errors.append({"region": region, "check": check.__name__, "error": error_code(exc)})

    findings.sort(key=lambda f: f.monthly_usd or 0, reverse=True)
    if apply_changes:
        apply(session, findings, now.date().isoformat(), stop, max_changes)

    return {
        "account": account,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "apply" if apply_changes else "dry-run",
        "regions": regions,
        "settings": asdict(settings),
        "summary": {
            "findings": len(findings),
            "estimated_monthly_usd": round(sum(f.monthly_usd or 0 for f in findings), 2),
            "without_estimate": sum(f.monthly_usd is None for f in findings),
        },
        "findings": [asdict(f) for f in findings],
        "errors": errors,
    }


def has_problems(report):
    """True if a check could not run or a change did not work."""
    return bool(report["errors"]) or any("failed" in f["action"] for f in report["findings"])
