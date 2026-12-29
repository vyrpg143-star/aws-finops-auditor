"""The only code that changes anything in AWS. Nothing here deletes a resource."""
import logging

from botocore.exceptions import BotoCoreError, ClientError

CANDIDATE_TAG = "finops-candidate"
log = logging.getLogger("auditor")


def apply(session, findings, today, stop=False, max_changes=10):
    """Tag each finding and, if asked, stop the ones that can be started again."""
    changed = 0
    for f in findings:
        if changed >= max_changes:
            f.action = "skipped: change limit reached"
            continue
        is_rds = f.check == "idle_rds"
        client = session.client("rds" if is_rds else "ec2", region_name=f.region)
        tag = [{"Key": CANDIDATE_TAG, "Value": today}]
        changed += 1
        try:
            if is_rds:
                client.add_tags_to_resource(ResourceName=f.arn, Tags=tag)
            else:
                client.create_tags(Resources=[f.resource_id], Tags=tag)
            f.action = "tagged"
            if stop and f.can_stop:
                if is_rds:
                    client.stop_db_instance(DBInstanceIdentifier=f.resource_id)
                else:
                    client.stop_instances(InstanceIds=[f.resource_id])
                f.action = "tagged and stopped"
        except (ClientError, BotoCoreError) as exc:
            log.error("Could not change %s: %s", f.resource_id, exc)
            done = "tagged, but stop failed" if f.action == "tagged" else "failed"
            f.action = f"{done}: {error_code(exc)}"


def error_code(exc):
    return exc.response["Error"]["Code"] if isinstance(exc, ClientError) else type(exc).__name__
