# AWS FinOps Auditor

[![CI](https://github.com/vyrpg143-star/aws-finops-auditor/actions/workflows/ci.yml/badge.svg)](https://github.com/vyrpg143-star/aws-finops-auditor/actions/workflows/ci.yml)

Finds AWS resources that cost money for nothing, such as disks attached to no server, and reports what
they cost. It changes nothing unless you ask it to, and it never deletes anything.

## Contents

- [What it finds](#what-it-finds)
- [How it works](#how-it-works)
- [Run it](#run-it)
- [Making changes safely](#making-changes-safely)
- [Schedule it in AWS](#schedule-it-in-aws)
- [IAM permissions](#iam-permissions)
- [Sample report](#sample-report)
- [Run the tests](#run-the-tests)
- [Troubleshooting](#troubleshooting)
- [Known limits](#known-limits)
- [Related projects](#related-projects)

## What it finds

| Check | Reported when | Cost shown |
|---|---|---|
| `unattached_volume` | EBS volume attached to nothing, created at least 7 days ago | Yes |
| `unused_elastic_ip` | Elastic IP associated with nothing | Yes |
| `old_snapshot` | Snapshot at least 90 days old that no AMI in the account uses | Upper limit |
| `idle_ec2` | CPU averaged below 5% on every one of the last 14 days | No |
| `idle_rds` | No database connections in the last 14 days | No |
| `idle_nat_gateway` | No traffic sent in the last 14 days | Yes |

If CloudWatch has too little data, the resource is **not** reported: missing data does not prove it is
idle. Tag anything with `finops-keep` (any value) to leave it out.

## How it works

```mermaid
flowchart LR
    Person -->|command line| Auditor
    Schedule[EventBridge: every Monday] --> Lambda[Lambda: always read-only] --> Auditor
    Auditor -->|read| AWS[EC2, RDS, CloudWatch]
    Auditor -->|JSON report| S3[(S3, encrypted)]
    Auditor -->|summary| Alerts[SNS or webhook]
```

| File | Job |
|---|---|
| `auditor/checks.py` | The six checks. Only reads |
| `auditor/actions.py` | The only code that changes anything |
| `auditor/audit.py` | Runs the checks in each region and builds the report |
| `auditor/output.py` | Text summary, S3, SNS and webhook |
| `auditor/__main__.py` | Command line |
| `auditor/lambda_handler.py` | Scheduled run |
| `infra/terraform/` | Bucket, key, permissions, function and schedule |

## Run it

You need Python 3.12 and an AWS login, for example from `aws configure sso`.

```
git clone https://github.com/vyrpg143-star/aws-finops-auditor.git
cd aws-finops-auditor
pip install -r requirements.txt
python -m auditor --regions us-east-1 ap-south-1
```

| Option | What it does |
|---|---|
| `--all-regions` | Scans every region enabled in the account |
| `--role-arn ARN` | Assumes this role first, for example in another account |
| `--output report.json` | Saves the full report to a file |
| `--bucket NAME` | Uploads the report to S3, encrypted with AES256 |
| `--kms-key ARN` | Encrypts the upload with this KMS key instead |
| `--sns-topic ARN` | Sends a short summary |
| `--help` | Shows everything, including the age and idle limits |

To alert Slack, put the webhook address in the `FINOPS_WEBHOOK_URL` environment variable. It is a
secret, so it is not a command-line option and is never logged.

**Login.** There is no setting for access keys. The auditor uses the standard AWS login order, so it
works with SSO, an instance role, or OIDC (`AWS_ROLE_ARN` with `AWS_WEB_IDENTITY_TOKEN_FILE`). With
`--role-arn`, only the scan and changes use that role; reports and alerts use your own login.

**Exit codes.** `0` everything worked. `1` nothing could run. `2` it ran, but a check, change, upload
or alert failed, so do not read a short list as "all clear".

With Docker, pass temporary credentials from your shell:

```
docker build -t finops-auditor .
docker run --rm -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN finops-auditor --regions us-east-1
```

## Making changes safely

```
python -m auditor --regions us-east-1 --apply --confirm-account 123456789012 --stop
```

| Guardrail | Effect |
|---|---|
| Dry run is the default | Nothing changes without `--apply` |
| `--confirm-account` | Refuses to run if you are logged in to a different account |
| `--apply` alone | Only adds the tag `finops-candidate` with today's date |
| `--stop` | Also stops idle EC2 and RDS, which can be started again |
| `--max-changes` | Changes at most 10 resources per run |
| No delete code | Deleting stays a human decision |

It never stops spot instances, instances in an Auto Scaling group, instances with local disks (which
lose their data), Aurora cluster members, or databases with replicas.

Before using `--stop`, know that a stopped EC2 instance gets a new public IP address when it starts
unless it has an Elastic IP, and that AWS starts a stopped RDS database again after 7 days.

## Schedule it in AWS

This creates a Lambda function that runs every Monday at 06:00 UTC. You need Terraform 1.10 or newer.

```
cd infra/terraform
terraform init
terraform apply -var="alert_email=you@example.com"
```

Click the link in the email from AWS, otherwise no alerts arrive. To test it now:

```
aws lambda invoke --function-name finops-auditor --cli-read-timeout 900 result.json
```

Settings such as `scan_regions` and `schedule` are in
[variables.tf](infra/terraform/variables.tf).

**Cost.** About $1 per month, nearly all of it for the KMS key. Prices change, so check the
[AWS calculator](https://calculator.aws/).

**Remove everything.** This also **deletes every stored report**:

```
terraform destroy
```

AWS keeps the KMS key for 7 more days in case it was a mistake, and does not charge for it then.

## IAM permissions

| Policy | Allows | Used by |
|---|---|---|
| `finops-auditor-scan` | Read actions only | The function. Attach it to a person's role for manual scans |
| `finops-auditor-apply` | Adding the `finops-candidate` tag, and stopping EC2 and RDS | Nobody, until you attach it |
| `deliver-report` | Writing to this bucket, key, topic and log group | The function |

The apply policy itself refuses to stop anything tagged `finops-keep`, so a bug in the code cannot
get around that tag. The exact actions are in [iam.tf](infra/terraform/iam.tf).

## Sample report

Made with the AWS simulator used in the tests, with `--volume-days 0`:

```
CHECK              REGION          RESOURCE                    USD/MONTH  DETAILS
unattached_volume  us-east-1       vol-0633d4fca48272700            8.00  100 GiB gp3, not attached, created 0 days ago

1 finding(s), about $8.00 per month
Dry run: nothing was changed.
```

```json
{
  "account": "123456789012",
  "generated_at": "2026-12-29T09:27:10Z",
  "mode": "dry-run",
  "regions": ["us-east-1"],
  "settings": {"volume_days": 0, "snapshot_days": 90, "idle_days": 14, "cpu_percent": 5.0},
  "summary": {"findings": 1, "estimated_monthly_usd": 8.0, "without_estimate": 0},
  "findings": [
    {
      "check": "unattached_volume",
      "region": "us-east-1",
      "resource_id": "vol-0633d4fca48272700",
      "arn": "arn:aws:ec2:us-east-1:123456789012:volume/vol-0633d4fca48272700",
      "reason": "100 GiB gp3, not attached, created 0 days ago",
      "monthly_usd": 8.0,
      "can_stop": false,
      "action": "none"
    }
  ],
  "errors": []
}
```

In S3 the name is `reports/<account>/<date and time>.json`.

## Run the tests

No AWS account is needed: [moto](https://docs.getmoto.org/) simulates AWS in memory, and
`terraform test` uses a mock provider.

```
pip install -r requirements-dev.txt
ruff check .
pytest
cd infra/terraform
terraform init -backend=false
terraform validate
terraform test
```

The [pipeline](.github/workflows/ci.yml) runs the same checks, then builds and scans the image.

## Troubleshooting

| Problem | What to do |
|---|---|
| `NOT CHECKED: ... (UnauthorizedOperation)` | The login lacks a permission. Attach the scan policy. |
| `AccessDenied` with `--role-arn` | The role's trust policy must allow your login, and may need `--external-id`. |
| `Unable to locate credentials` | Log in first, for example with `aws sso login`. |
| An idle server is missing | It is under 14 days old, has a busy day, or has too little CloudWatch data. |
| No alert email | Click the confirmation link AWS sent. |

## Known limits

- Prices are us-east-1 list prices stored in [prices.py](auditor/prices.py). Other regions differ.
- EC2 and RDS have no cost estimate, because it depends on size, licence and discounts.
- Low CPU does not always mean unused: a server can be busy with memory or network. Check first.
- AWS does not say when a volume was detached, so its age counts from when it was created.
- AMIs that belong to other accounts but use your snapshots are not seen.
- The scheduled run covers one account. Use `--role-arn` by hand for others.
- Lambda stops after 15 minutes, which may be too short for very large accounts.
- Terraform state is stored on your computer. For a team, use an S3 backend.

## Related projects

| Project | What it shows |
|---|---|
| [EKS Platform](https://github.com/vyrpg143-star/eks-platform) | Terraform, Kubernetes and keyless deployment from GitHub Actions |
| [Uptime Monitor](https://github.com/vyrpg143-star/uptime-monitor) | Docker Compose, MySQL and a build, test, scan and publish pipeline |
