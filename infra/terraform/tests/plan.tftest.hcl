# Runs with a pretend AWS provider, so it needs no account and costs nothing.
mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
}

run "scheduled_function_is_read_only" {
  command = plan

  assert {
    condition = alltrue([
      for action in data.aws_iam_policy_document.scan.statement[0].actions :
      can(regex(":(Describe|Get|List)", action))
    ])
    error_message = "The scan policy must only contain read actions."
  }

  assert {
    condition     = aws_iam_role_policy_attachment.scan.role == var.name && length(aws_sns_topic_subscription.email) == 0
    error_message = "Unexpected role or email subscription."
  }
}

run "code_package_includes_every_module" {
  command = plan

  assert {
    condition     = length(data.archive_file.code.source) == length(fileset("${path.module}/../..", "auditor/*.py"))
    error_message = "The Lambda package is missing files."
  }
}

run "empty_region_list_is_rejected" {
  command = plan

  variables {
    scan_regions = []
  }

  expect_failures = [var.scan_regions]
}
