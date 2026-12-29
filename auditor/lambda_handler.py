"""Scheduled run. It has no apply option, so it can never change a resource."""
import logging
import os

import boto3

from auditor import audit, output
from auditor.checks import Settings

logging.getLogger().setLevel(logging.INFO)


def handler(event, context):
    session = boto3.Session()
    regions = os.environ["SCAN_REGIONS"].split(",")
    if regions == ["all"]:
        regions = audit.enabled_regions(session)
    report = audit.run(session, audit.account_id(session), regions, Settings())
    location = output.upload(session, report, os.environ["REPORT_BUCKET"], os.environ["KMS_KEY_ARN"])
    output.notify_sns(session, os.environ["SNS_TOPIC_ARN"], output.message(report, location))
    if report["errors"]:
        # Shows up as a failed run in Lambda's metrics. The report is already saved.
        raise RuntimeError(f"{len(report['errors'])} check(s) failed, see {location}")
    return {"report": location, **report["summary"]}
