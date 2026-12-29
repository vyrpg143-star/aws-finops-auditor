output "report_bucket" {
  value = aws_s3_bucket.reports.bucket
}

output "kms_key_arn" {
  value = aws_kms_key.reports.arn
}

output "function_name" {
  value = aws_lambda_function.auditor.function_name
}

output "sns_topic_arn" {
  value = aws_sns_topic.alerts.arn
}

output "scan_policy_arn" {
  value = aws_iam_policy.scan.arn
}

output "apply_policy_arn" {
  description = "Not attached to anything. See the README before using it."
  value       = aws_iam_policy.apply.arn
}
