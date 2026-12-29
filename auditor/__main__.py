"""Command line: python -m auditor --help"""
import argparse
import json
import logging
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from auditor import audit, output
from auditor.checks import Settings

log = logging.getLogger("auditor")


def parse(argv):
    p = argparse.ArgumentParser(prog="auditor", description="Find AWS resources that cost money for nothing.")
    where = p.add_argument_group("what to scan")
    regions = where.add_mutually_exclusive_group()
    regions.add_argument("--regions", nargs="+", metavar="REGION", help="default: your configured region")
    regions.add_argument("--all-regions", action="store_true", help="every region enabled in the account")
    where.add_argument("--role-arn", help="role to assume before scanning")
    where.add_argument("--external-id", help="external ID, if the role requires one")

    limits = p.add_argument_group("limits")
    limits.add_argument("--volume-days", type=int, default=7, help="minimum volume age (default: 7)")
    limits.add_argument("--snapshot-days", type=int, default=90, help="minimum snapshot age (default: 90)")
    limits.add_argument("--idle-days", type=int, choices=range(2, 64), default=14, metavar="2-63",
                        help="how long a resource must be idle (default: 14)")
    limits.add_argument("--cpu-percent", type=float, default=5.0, help="EC2 idle limit (default: 5)")

    out = p.add_argument_group("output")
    out.add_argument("--output", type=Path, help="save the JSON report to this file")
    out.add_argument("--bucket", help="upload the JSON report to this S3 bucket")
    out.add_argument("--kms-key", help="KMS key for the upload (default: AES256)")
    out.add_argument("--sns-topic", help="SNS topic ARN for a short summary")

    change = p.add_argument_group("changes (off by default)")
    mode = change.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="only report; this is the default")
    mode.add_argument("--apply", action="store_true", help="tag findings; needs --confirm-account")
    change.add_argument("--confirm-account", metavar="ID", help="must match the account being changed")
    change.add_argument("--stop", action="store_true", help="with --apply, also stop idle EC2 and RDS")
    change.add_argument("--max-changes", type=int, default=10, help="most resources to change (default: 10)")

    args = p.parse_args(argv)
    if args.apply and not args.confirm_account:
        p.error("--apply needs --confirm-account with the 12-digit account ID")
    if not args.apply and (args.stop or args.confirm_account):
        p.error("--stop and --confirm-account only work with --apply")
    if args.kms_key and not args.bucket:
        p.error("--kms-key only works with --bucket")
    return args


def main(argv=None):
    """Return 0 if everything worked, 1 if nothing could run, 2 if the result is incomplete."""
    args = parse(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        # Reports and alerts use your own login. Scanning uses the assumed role, if any.
        home = boto3.Session()
        target = audit.assume_role(home, args.role_arn, args.external_id) if args.role_arn else home
        account = audit.account_id(target)
        if args.apply and account != args.confirm_account:
            log.error("Logged in to account %s, not %s. Nothing was changed.", account, args.confirm_account)
            return 1
        regions = audit.enabled_regions(target) if args.all_regions else args.regions or [target.region_name]
        if regions == [None]:
            log.error("No region set. Use --regions, --all-regions or AWS_REGION.")
            return 1
        settings = Settings(args.volume_days, args.snapshot_days, args.idle_days, args.cpu_percent)
        report = audit.run(target, account, regions, settings, args.apply, args.stop, args.max_changes)
    except (ClientError, BotoCoreError) as exc:
        log.error("%s", exc)
        return 1

    print(output.as_text(report))
    failed = not deliver(home, report, args)
    return 2 if failed or audit.has_problems(report) else 0


def deliver(session, report, args):
    """Try every destination, even if one fails. True if all of them worked."""
    webhook = os.getenv("FINOPS_WEBHOOK_URL")
    ok, location = True, None

    def attempt(name, action):
        nonlocal ok
        try:
            return action()
        except (ClientError, BotoCoreError, OSError, ValueError) as exc:
            ok = False
            # Only the type: a webhook error could contain the secret address.
            log.error("%s failed: %s", name, type(exc).__name__)

    if args.output:
        attempt("Saving the file", lambda: args.output.write_text(json.dumps(report, indent=2), "utf-8"))
    if args.bucket:
        location = attempt("S3 upload", lambda: output.upload(session, report, args.bucket, args.kms_key))
        if location:
            print(f"Report: {location}")
    text = output.message(report, location)
    if args.sns_topic:
        attempt("SNS alert", lambda: output.notify_sns(session, args.sns_topic, text))
    if webhook:
        attempt("Webhook alert", lambda: output.notify_webhook(webhook, text))
    return ok


if __name__ == "__main__":
    sys.exit(main())
