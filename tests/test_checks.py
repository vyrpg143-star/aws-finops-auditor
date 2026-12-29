from datetime import UTC, datetime, timedelta

import pytest

from auditor.checks import KEEP_TAG, Scanner, Settings
from tests.conftest import REGION

ACCOUNT = "123456789012"
KEEP = [{"Key": KEEP_TAG, "Value": "yes"}]


def scanner(session, days_later=100):
    """Everything in a test is created today, so look at it from the future."""
    return Scanner(session, ACCOUNT, REGION, Settings(), datetime.now(UTC) + timedelta(days=days_later))


def ids(findings):
    return [f.resource_id for f in findings]


def volume(ec2, tags=()):
    spec = [{"ResourceType": "volume", "Tags": list(tags)}] if tags else []
    return ec2.create_volume(
        AvailabilityZone=f"{REGION}a", Size=100, VolumeType="gp3", TagSpecifications=spec
    )["VolumeId"]


def instance(ec2):
    started = ec2.run_instances(ImageId="ami-12345678", MinCount=1, MaxCount=1, InstanceType="t3.micro")
    return started["Instances"][0]["InstanceId"]


def metric(session, s, namespace, name, dimension, value, numbers):
    """Store one number per day, ending at the scanner's idea of now."""
    for day, number in enumerate(numbers):
        session.client("cloudwatch").put_metric_data(
            Namespace=namespace,
            MetricData=[{
                "MetricName": name,
                "Dimensions": [{"Name": dimension, "Value": value}],
                "Timestamp": s.now - timedelta(days=day, hours=1),
                "Value": number,
            }],
        )


def test_unattached_volume_is_found_with_its_cost(session):
    ec2 = session.client("ec2")
    lost = volume(ec2)
    volume(ec2, KEEP)
    [found] = scanner(session).unattached_volumes()
    assert (found.resource_id, found.monthly_usd) == (lost, 8.0)
    assert found.arn == f"arn:aws:ec2:{REGION}:{ACCOUNT}:volume/{lost}"


def test_attached_and_new_volumes_are_ignored(session):
    ec2 = session.client("ec2")
    ec2.attach_volume(VolumeId=volume(ec2), InstanceId=instance(ec2), Device="/dev/sdf")
    assert scanner(session).unattached_volumes() == []
    volume(ec2)
    assert scanner(session, days_later=1).unattached_volumes() == []


def test_only_unused_addresses_are_found(session):
    ec2 = session.client("ec2")
    unused = ec2.allocate_address(Domain="vpc")["AllocationId"]
    used = ec2.allocate_address(Domain="vpc")["AllocationId"]
    ec2.associate_address(AllocationId=used, InstanceId=instance(ec2))
    assert ids(scanner(session).unused_addresses()) == [unused]


def test_old_snapshot_is_found_unless_an_ami_uses_it(session):
    ec2 = session.client("ec2")
    old = ec2.create_snapshot(VolumeId=volume(ec2))["SnapshotId"]
    ec2.create_image(InstanceId=instance(ec2), Name="in-use")
    assert ids(scanner(session).old_snapshots()) == [old]
    assert scanner(session, days_later=30).old_snapshots() == []


@pytest.mark.parametrize(
    "cpu,is_found",
    [
        ([1.0] * 14, True),
        ([1.0] * 13 + [60.0], False),  # one busy day is enough to keep it
        ([1.0] * 5, False),  # missing data is not proof of being idle
        ([], False),
    ],
)
def test_idle_instance(session, cpu, is_found):
    s = scanner(session)
    i = instance(session.client("ec2"))
    metric(session, s, "AWS/EC2", "CPUUtilization", "InstanceId", i, cpu)
    found = s.idle_instances()
    assert ids(found) == ([i] if is_found else [])
    assert all(f.can_stop and f.monthly_usd is None for f in found)


def test_auto_scaling_instance_is_reported_but_cannot_be_stopped(session):
    s = scanner(session)
    i = instance(session.client("ec2"))
    metric(session, s, "AWS/EC2", "CPUUtilization", "InstanceId", i, [1.0] * 14)
    real = s.ec2.get_paginator

    def with_group_tag(operation):
        paginator = real(operation)
        page = paginator.paginate().build_full_result()
        page["Reservations"][0]["Instances"][0]["Tags"] = [{"Key": "aws:autoscaling:groupName", "Value": "g"}]
        paginator.paginate = lambda **_: [page]
        return paginator

    s.ec2.get_paginator = with_group_tag
    assert [f.can_stop for f in s.idle_instances()] == [False]


@pytest.mark.parametrize("connections,is_found", [([0] * 14, True), ([0] * 13 + [1], False), ([], False)])
def test_idle_database(session, connections, is_found):
    s = scanner(session)
    session.client("rds").create_db_instance(
        DBInstanceIdentifier="shop", DBInstanceClass="db.t4g.micro", Engine="mysql",
        AllocatedStorage=20, MasterUsername="admin", MasterUserPassword="not-a-real-password",
    )
    metric(session, s, "AWS/RDS", "DatabaseConnections", "DBInstanceIdentifier", "shop", connections)
    assert ids(s.idle_databases()) == (["shop"] if is_found else [])


@pytest.mark.parametrize("sent,is_found", [([0] * 14, True), ([0] * 13 + [500], False)])
def test_idle_nat_gateway(session, sent, is_found):
    s = scanner(session)
    ec2 = session.client("ec2")
    subnet = ec2.describe_subnets()["Subnets"][0]["SubnetId"]
    nat = ec2.create_nat_gateway(SubnetId=subnet, ConnectivityType="private")["NatGateway"]["NatGatewayId"]
    metric(session, s, "AWS/NATGateway", "BytesOutToDestination", "NatGatewayId", nat, sent)
    assert ids(s.idle_nat_gateways()) == ([nat] if is_found else [])
