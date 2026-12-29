"""The checks. Each one only reads from AWS and returns a list of findings."""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from auditor import prices

KEEP_TAG = "finops-keep"


@dataclass
class Settings:
    volume_days: int = 7
    snapshot_days: int = 90
    idle_days: int = 14
    cpu_percent: float = 5.0


@dataclass
class Finding:
    check: str
    region: str
    resource_id: str
    arn: str
    reason: str
    # None means "not estimated", which is different from costing nothing.
    monthly_usd: float | None
    # Set only when stopping the resource is possible and can be undone.
    can_stop: bool = False
    action: str = "none"


def tags_of(resource, key="Tags"):
    return {t["Key"]: t["Value"] for t in resource.get(key, [])}


def pages(client, operation, key, **kwargs):
    for page in client.get_paginator(operation).paginate(**kwargs):
        yield from page[key]


class Scanner:
    """Runs the checks in one region of one account."""

    def __init__(self, session, account, region, settings, now=None):
        self.account = account
        self.region = region
        self.settings = settings
        self.now = now or datetime.now(UTC)
        self.partition = session.get_partition_for_region(region)
        self.ec2 = session.client("ec2", region_name=region)
        self.rds = session.client("rds", region_name=region)
        self.cloudwatch = session.client("cloudwatch", region_name=region)

    def finding(self, check, kind, resource_id, reason, monthly_usd, **extra):
        owner = "" if kind == "snapshot" else self.account  # snapshot ARNs have no account ID
        arn = f"arn:{self.partition}:ec2:{self.region}:{owner}:{kind}/{resource_id}"
        return Finding(check, self.region, resource_id, arn, reason, monthly_usd, **extra)

    def age_days(self, when):
        return (self.now - when).days

    def daily(self, namespace, metric, dimension, value, statistic):
        """One number per day, or None if there is not enough data to judge.

        Missing data must never be read as "idle".
        """
        days = self.settings.idle_days
        points = self.cloudwatch.get_metric_statistics(
            Namespace=namespace,
            MetricName=metric,
            Dimensions=[{"Name": dimension, "Value": value}],
            StartTime=self.now - timedelta(days=days),
            EndTime=self.now,
            Period=86400,
            Statistics=[statistic],
        )["Datapoints"]
        return [p[statistic] for p in points] if len(points) >= days - 1 else None

    def unattached_volumes(self):
        found = []
        available = [{"Name": "status", "Values": ["available"]}]
        for v in pages(self.ec2, "describe_volumes", "Volumes", Filters=available):
            age = self.age_days(v["CreateTime"])
            if KEEP_TAG in tags_of(v) or age < self.settings.volume_days:
                continue
            reason = f"{v['Size']} GiB {v['VolumeType']}, not attached, created {age} days ago"
            cost = prices.volume(v["VolumeType"], v["Size"])
            found.append(self.finding("unattached_volume", "volume", v["VolumeId"], reason, cost))
        return found

    def unused_addresses(self):
        return [
            self.finding(
                "unused_elastic_ip", "elastic-ip", a["AllocationId"],
                f"{a['PublicIp']} is not associated with anything", prices.PUBLIC_IPV4,
            )
            for a in self.ec2.describe_addresses()["Addresses"]
            if "AssociationId" not in a and "AllocationId" in a and KEEP_TAG not in tags_of(a)
        ]

    def old_snapshots(self):
        # A snapshot behind an AMI is in use, however old it is.
        in_use = {
            mapping["Ebs"]["SnapshotId"]
            for image in pages(self.ec2, "describe_images", "Images", Owners=["self"])
            for mapping in image.get("BlockDeviceMappings", [])
            if "SnapshotId" in mapping.get("Ebs", {})
        }
        found = []
        for s in pages(self.ec2, "describe_snapshots", "Snapshots", OwnerIds=["self"]):
            age = self.age_days(s["StartTime"])
            if s["SnapshotId"] in in_use or KEEP_TAG in tags_of(s) or age < self.settings.snapshot_days:
                continue
            reason = f"{age} days old, {s['VolumeSize']} GiB source volume, not used by an AMI"
            cost = prices.snapshot(s["VolumeSize"])
            found.append(self.finding("old_snapshot", "snapshot", s["SnapshotId"], reason, cost))
        return found

    def idle_instances(self):
        found = []
        running = [{"Name": "instance-state-name", "Values": ["running"]}]
        for reservation in pages(self.ec2, "describe_instances", "Reservations", Filters=running):
            for i in reservation["Instances"]:
                tags = tags_of(i)
                if KEEP_TAG in tags or self.age_days(i["LaunchTime"]) < self.settings.idle_days:
                    continue
                cpu = self.daily("AWS/EC2", "CPUUtilization", "InstanceId", i["InstanceId"], "Average")
                if cpu is None or max(cpu) >= self.settings.cpu_percent:
                    continue
                # An Auto Scaling group would replace a stopped instance, a spot
                # instance may not restart, and local disks lose their data.
                can_stop = (
                    "aws:autoscaling:groupName" not in tags
                    and i.get("InstanceLifecycle") != "spot"
                    and i.get("RootDeviceType") == "ebs"
                    and not self.has_local_disk(i["InstanceType"])
                )
                reason = (
                    f"{i['InstanceType']}, busiest day averaged {max(cpu):.1f}% CPU "
                    f"in {self.settings.idle_days} days"
                )
                found.append(
                    self.finding("idle_ec2", "instance", i["InstanceId"], reason, None, can_stop=can_stop)
                )
        return found

    def has_local_disk(self, instance_type):
        types = self.ec2.describe_instance_types(InstanceTypes=[instance_type])["InstanceTypes"]
        return types[0].get("InstanceStorageSupported", True)

    def idle_databases(self):
        found = []
        for db in pages(self.rds, "describe_db_instances", "DBInstances"):
            name = db["DBInstanceIdentifier"]
            if (
                db["DBInstanceStatus"] != "available"
                or KEEP_TAG in tags_of(db, "TagList")
                or self.age_days(db["InstanceCreateTime"]) < self.settings.idle_days
            ):
                continue
            connections = self.daily(
                "AWS/RDS", "DatabaseConnections", "DBInstanceIdentifier", name, "Maximum"
            )
            if connections is None or max(connections) > 0:
                continue
            # AWS does not allow stopping cluster members or replicas this way.
            can_stop = not (
                db.get("DBClusterIdentifier")
                or db.get("ReadReplicaSourceDBInstanceIdentifier")
                or db.get("ReadReplicaDBInstanceIdentifiers")
            )
            size = f"{db['DBInstanceClass']} {db['Engine']}"
            reason = f"{size}, no connections in {self.settings.idle_days} days"
            found.append(
                Finding("idle_rds", self.region, name, db["DBInstanceArn"], reason, None, can_stop)
            )
        return found

    def idle_nat_gateways(self):
        found = []
        available = [{"Name": "state", "Values": ["available"]}]
        for nat in pages(self.ec2, "describe_nat_gateways", "NatGateways", Filters=available):
            if KEEP_TAG in tags_of(nat) or self.age_days(nat["CreateTime"]) < self.settings.idle_days:
                continue
            nat_id = nat["NatGatewayId"]
            sent = self.daily("AWS/NATGateway", "BytesOutToDestination", "NatGatewayId", nat_id, "Sum")
            if sent is None or sum(sent) > 0:
                continue
            reason = f"sent no traffic in {self.settings.idle_days} days"
            found.append(self.finding("idle_nat_gateway", "natgateway", nat_id, reason, prices.NAT_GATEWAY))
        return found

    CHECKS = (
        unattached_volumes, unused_addresses, old_snapshots,
        idle_instances, idle_databases, idle_nat_gateways,
    )
