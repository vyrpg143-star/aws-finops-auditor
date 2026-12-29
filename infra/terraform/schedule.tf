# The function needs only this code: AWS already includes boto3 in the runtime.
data "archive_file" "code" {
  type        = "zip"
  output_path = "${path.module}/build/auditor.zip"

  dynamic "source" {
    for_each = fileset("${path.module}/../..", "auditor/*.py")
    content {
      filename = source.value
      content  = file("${path.module}/../../${source.value}")
    }
  }
}

resource "aws_cloudwatch_log_group" "auditor" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = 30
}

resource "aws_lambda_function" "auditor" {
  function_name    = var.name
  role             = aws_iam_role.auditor.arn
  runtime          = "python3.12"
  handler          = "auditor.lambda_handler.handler"
  filename         = data.archive_file.code.output_path
  source_code_hash = data.archive_file.code.output_base64sha256
  timeout          = 900
  memory_size      = 256

  environment {
    variables = {
      SCAN_REGIONS  = join(",", var.scan_regions)
      REPORT_BUCKET = aws_s3_bucket.reports.bucket
      KMS_KEY_ARN   = aws_kms_key.reports.arn
      SNS_TOPIC_ARN = aws_sns_topic.alerts.arn
    }
  }

  depends_on = [
    aws_cloudwatch_log_group.auditor,
    aws_iam_role_policy.deliver,
    aws_iam_role_policy_attachment.scan,
  ]
}

resource "aws_cloudwatch_event_rule" "schedule" {
  name                = var.name
  description         = "Starts the FinOps audit"
  schedule_expression = var.schedule
}

resource "aws_cloudwatch_event_target" "auditor" {
  rule = aws_cloudwatch_event_rule.schedule.name
  arn  = aws_lambda_function.auditor.arn
}

resource "aws_lambda_permission" "schedule" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.auditor.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.schedule.arn
}

resource "aws_sns_topic" "alerts" {
  name              = "${var.name}-alerts"
  kms_master_key_id = "alias/aws/sns"
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == null ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}
