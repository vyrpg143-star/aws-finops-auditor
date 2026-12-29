variable "region" {
  description = "Region that holds the bucket, the function and the schedule."
  type        = string
  default     = "us-east-1"
}

variable "name" {
  description = "Prefix for every resource name."
  type        = string
  default     = "finops-auditor"
}

variable "scan_regions" {
  description = "Regions to scan, or [\"all\"] for every enabled region."
  type        = list(string)
  default     = ["us-east-1"]

  validation {
    condition     = length(var.scan_regions) > 0
    error_message = "Give at least one region."
  }
}

variable "schedule" {
  description = "When to run, in UTC. The default is every Monday at 06:00."
  type        = string
  default     = "cron(0 6 ? * MON *)"
}

variable "alert_email" {
  description = "Address for the summary. AWS emails a link that must be clicked first. Null means no email."
  type        = string
  default     = null
}

variable "report_days" {
  description = "Days to keep each report."
  type        = number
  default     = 90
}
