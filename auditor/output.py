"""Shows the report, stores it in S3 and sends alerts."""
import json
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def as_text(report):
    s = report["summary"]
    lines = [f"Account {report['account']} | {report['mode']} | {', '.join(report['regions'])}", ""]
    if report["findings"]:
        lines.append(f"{'CHECK':<18} {'REGION':<15} {'RESOURCE':<27} {'USD/MONTH':>9}  DETAILS")
    for f in report["findings"]:
        cost = "-" if f["monthly_usd"] is None else f"{f['monthly_usd']:.2f}"
        action = "" if f["action"] == "none" else f" [{f['action']}]"
        lines.append(
            f"{f['check']:<18} {f['region']:<15} {f['resource_id']:<27} {cost:>9}  {f['reason']}{action}"
        )
    lines += ["", headline(report)]
    if s["without_estimate"]:
        lines.append(f"{s['without_estimate']} EC2 or RDS finding(s) have no cost estimate.")
    for e in report["errors"]:
        lines.append(f"NOT CHECKED: {e['check']} in {e['region']} ({e['error']})")
    if report["mode"] == "dry-run":
        lines.append("Dry run: nothing was changed.")
    return "\n".join(lines)


def headline(report):
    s = report["summary"]
    text = f"{s['findings']} finding(s), about ${s['estimated_monthly_usd']:.2f} per month"
    return text + (f", {len(report['errors'])} check(s) failed" if report["errors"] else "")


def upload(session, report, bucket, kms_key=None):
    """Save the report under a dated name and return its S3 address."""
    stamp = report["generated_at"].replace("-", "").replace(":", "")
    key = f"reports/{report['account']}/{stamp}.json"
    encryption = (
        {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": kms_key}
        if kms_key
        else {"ServerSideEncryption": "AES256"}
    )
    session.client("s3").put_object(
        Bucket=bucket, Key=key, Body=json.dumps(report, indent=2).encode(),
        ContentType="application/json", **encryption,
    )
    return f"s3://{bucket}/{key}"


def message(report, location=None):
    text = f"AWS account {report['account']}: {headline(report)}"
    return f"{text}\nFull report: {location}" if location else text


def notify_sns(session, topic_arn, text):
    region = topic_arn.split(":")[3]
    session.client("sns", region_name=region).publish(
        TopicArn=topic_arn, Subject="AWS FinOps audit", Message=text
    )


def notify_webhook(url, text):
    """Send a Slack-style message. The address is a secret, so it is never logged."""
    if urlsplit(url).scheme != "https":
        raise ValueError("The webhook address must start with https://")
    body = json.dumps({"text": text}).encode()
    with urlopen(Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=10):
        pass
