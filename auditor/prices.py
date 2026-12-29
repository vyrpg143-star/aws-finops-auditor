"""Approximate us-east-1 list prices in USD per month, used only for estimates.

Other regions, discounts and provisioned IOPS or throughput are not included.
"""
HOURS = 730
PUBLIC_IPV4 = round(0.005 * HOURS, 2)
NAT_GATEWAY = round(0.045 * HOURS, 2)
SNAPSHOT_GB = 0.05
VOLUME_GB = {
    "gp3": 0.08, "gp2": 0.10, "io1": 0.125, "io2": 0.125, "st1": 0.045, "sc1": 0.015, "standard": 0.05,
}


def volume(kind, gib):
    return round(VOLUME_GB[kind] * gib, 2) if kind in VOLUME_GB else None


def snapshot(gib):
    # Upper limit: snapshots are incremental, and AWS does not report their real size here.
    return round(SNAPSHOT_GB * gib, 2)
