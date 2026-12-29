# What a scan needs. These actions can only read, and AWS does not support
# limiting most of them to single resources, so the resource is "*".
data "aws_iam_policy_document" "scan" {
  statement {
    sid = "ReadOnlyScan"
    actions = [
      "cloudwatch:GetMetricStatistics",
      "ec2:DescribeAddresses",
      "ec2:DescribeImages",
      "ec2:DescribeInstances",
      "ec2:DescribeInstanceTypes",
      "ec2:DescribeNatGateways",
      "ec2:DescribeRegions",
      "ec2:DescribeSnapshots",
      "ec2:DescribeVolumes",
      "rds:DescribeDBInstances",
      "rds:ListTagsForResource",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_policy" "scan" {
  name        = "${var.name}-scan"
  description = "Read-only access for the FinOps auditor"
  policy      = data.aws_iam_policy_document.scan.json
}

# What --apply needs. Nothing uses this policy until you attach it to a person's
# role yourself. The scheduled function never gets it.
data "aws_iam_policy_document" "apply" {
  statement {
    sid     = "TagCandidatesOnly"
    actions = ["ec2:CreateTags", "rds:AddTagsToResource"]
    resources = [
      "arn:${local.partition}:ec2:*:${local.account}:elastic-ip/*",
      "arn:${local.partition}:ec2:*:${local.account}:instance/*",
      "arn:${local.partition}:ec2:*:${local.account}:natgateway/*",
      "arn:${local.partition}:ec2:*:${local.account}:volume/*",
      "arn:${local.partition}:ec2:*::snapshot/*",
      "arn:${local.partition}:rds:*:${local.account}:db:*",
    ]

    condition {
      test     = "ForAllValues:StringEquals"
      variable = "aws:TagKeys"
      values   = ["finops-candidate"]
    }
  }

  # Even with a bug in the code, IAM refuses to stop anything tagged finops-keep.
  statement {
    sid     = "StopUnlessKept"
    actions = ["ec2:StopInstances", "rds:StopDBInstance"]
    resources = [
      "arn:${local.partition}:ec2:*:${local.account}:instance/*",
      "arn:${local.partition}:rds:*:${local.account}:db:*",
    ]

    condition {
      test     = "Null"
      variable = "aws:ResourceTag/finops-keep"
      values   = ["true"]
    }
  }
}

resource "aws_iam_policy" "apply" {
  name        = "${var.name}-apply"
  description = "Lets a person tag and stop resources with the FinOps auditor"
  policy      = data.aws_iam_policy_document.apply.json
}

data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "auditor" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy_attachment" "scan" {
  role       = aws_iam_role.auditor.name
  policy_arn = aws_iam_policy.scan.arn
}

data "aws_iam_policy_document" "deliver" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.reports.arn}/reports/*"]
  }

  statement {
    actions   = ["kms:GenerateDataKey"]
    resources = [aws_kms_key.reports.arn]
  }

  statement {
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }

  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.auditor.arn}:*"]
  }
}

resource "aws_iam_role_policy" "deliver" {
  name   = "deliver-report"
  role   = aws_iam_role.auditor.id
  policy = data.aws_iam_policy_document.deliver.json
}
