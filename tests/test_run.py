"""Tests the whole program, from the command line to S3 and SNS."""
import json

import boto3
import pytest
from botocore.exceptions import ClientError

from auditor import __main__ as cli
from auditor import actions, audit, lambda_handler, output
from auditor.checks import Finding, Scanner, Settings
from tests.conftest import REGION
from tests.test_checks import ACCOUNT, instance, volume

APPLY = ["--volume-days", "0", "--apply", "--confirm-account", ACCOUNT]


def tag_keys(session, resource_id):
    filters = [{"Name": "resource-id", "Values": [resource_id]}]
    return [t["Key"] for t in session.client("ec2").describe_tags(Filters=filters)["Tags"]]


def state(session, instance_id):
    found = session.client("ec2").describe_instances(InstanceIds=[instance_id])
    return found["Reservations"][0]["Instances"][0]["State"]["Name"]


def idle(instance_id, can_stop=True):
    return Finding("idle_ec2", REGION, instance_id, "arn", "idle", None, can_stop)


def test_default_is_a_dry_run(session, capsys):
    v = volume(session.client("ec2"))
    assert cli.main(["--volume-days", "0"]) == 0
    assert tag_keys(session, v) == []
    text = capsys.readouterr().out
    assert v in text and "$8.00 per month" in text and "nothing was changed" in text


def test_apply_tags_but_never_deletes(session):
    v = volume(session.client("ec2"))
    assert cli.main(APPLY) == 0
    assert tag_keys(session, v) == [actions.CANDIDATE_TAG]


def test_apply_refuses_the_wrong_account(session):
    v = volume(session.client("ec2"))
    assert cli.main([*APPLY[:-1], "999999999999"]) == 1
    assert tag_keys(session, v) == []


@pytest.mark.parametrize(
    "args",
    [["--apply"], ["--stop"], ["--apply", "--dry-run", "--confirm-account", ACCOUNT], ["--kms-key", "k"]],
)
def test_unsafe_or_pointless_options_are_rejected(args):
    with pytest.raises(SystemExit):
        cli.parse(args)


@pytest.mark.parametrize(
    "stop,can_stop,expected", [(False, True, "running"), (True, False, "running"), (True, True, "stopped")]
)
def test_stop_needs_both_the_flag_and_a_safe_instance(session, stop, can_stop, expected):
    i = instance(session.client("ec2"))
    actions.apply(session, [idle(i, can_stop)], "2026-01-01", stop=stop)
    assert state(session, i) == expected


def test_change_limit(session):
    findings = [idle(instance(session.client("ec2"))) for _ in range(3)]
    actions.apply(session, findings, "2026-01-01", max_changes=2)
    assert [f.action for f in findings] == ["tagged", "tagged", "skipped: change limit reached"]


def test_failed_change_is_reported(session):
    finding = idle("i-00000000000000000")
    actions.apply(session, [finding], "2026-01-01", stop=True)
    assert finding.action.startswith("tagged, but stop failed: InvalidInstanceID")


def test_one_blocked_check_does_not_hide_the_others(session, monkeypatch):
    def denied(self):
        raise ClientError({"Error": {"Code": "UnauthorizedOperation"}}, "DescribeAddresses")

    v = volume(session.client("ec2"))
    monkeypatch.setattr(Scanner, "CHECKS", (denied, Scanner.unattached_volumes))
    report = audit.run(session, ACCOUNT, [REGION], Settings(volume_days=0))
    assert [f["resource_id"] for f in report["findings"]] == [v]
    assert report["errors"] == [{"region": REGION, "check": "denied", "error": "UnauthorizedOperation"}]
    assert audit.has_problems(report)


def test_scans_every_region_given(session):
    for region in (REGION, "ap-south-1"):
        session.client("ec2", region_name=region).allocate_address(Domain="vpc")
    report = audit.run(session, ACCOUNT, [REGION, "ap-south-1"], Settings())
    assert {f["region"] for f in report["findings"]} == {REGION, "ap-south-1"}


def test_report_file_and_encrypted_upload(session, tmp_path):
    session.client("s3").create_bucket(Bucket="reports")
    path = tmp_path / "report.json"
    assert cli.main(["--bucket", "reports", "--output", str(path)]) == 0
    s3 = session.client("s3")
    [item] = s3.list_objects_v2(Bucket="reports")["Contents"]
    stored = s3.get_object(Bucket="reports", Key=item["Key"])
    assert item["Key"].startswith(f"reports/{ACCOUNT}/")
    assert stored["ServerSideEncryption"] == "AES256"
    assert json.loads(stored["Body"].read()) == json.loads(path.read_text("utf-8"))


def test_failed_upload_gives_exit_code_2():
    assert cli.main(["--bucket", "missing"]) == 2


def test_webhook_failure_does_not_reveal_the_address(monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise OSError("https://hooks.example.com/secret")

    monkeypatch.setenv("FINOPS_WEBHOOK_URL", "https://hooks.example.com/secret")
    monkeypatch.setattr(output, "urlopen", fail)
    assert cli.main([]) == 2
    assert "Webhook alert failed" in caplog.text and "secret" not in caplog.text


def test_webhook_must_be_https():
    with pytest.raises(ValueError):
        output.notify_webhook("http://example.com", "hi")


def test_assume_role_uses_temporary_keys(session):
    other = audit.assume_role(session, "arn:aws:iam::210987654321:role/auditor", "id")
    assert other.get_credentials().token
    assert audit.account_id(other) == "210987654321"


def test_scheduled_run_saves_a_report_and_changes_nothing(session, monkeypatch):
    v = volume(session.client("ec2"))
    session.client("s3").create_bucket(Bucket="reports")
    key = boto3.client("kms").create_key()["KeyMetadata"]["Arn"]
    topic = session.client("sns").create_topic(Name="alerts")["TopicArn"]
    for name, value in {
        "SCAN_REGIONS": REGION, "REPORT_BUCKET": "reports", "KMS_KEY_ARN": key, "SNS_TOPIC_ARN": topic,
    }.items():
        monkeypatch.setenv(name, value)
    result = lambda_handler.handler({}, None)
    head = session.client("s3").head_object(Bucket="reports", Key=result["report"].split("/", 3)[3])
    assert (head["ServerSideEncryption"], head["SSEKMSKeyId"]) == ("aws:kms", key)
    assert tag_keys(session, v) == []
