data "aws_caller_identity" "current" {}

locals {
  name       = var.project_name
  account_id = data.aws_caller_identity.current.account_id

  tags = {
    Project   = var.project_name
    ManagedBy = "terraform"
  }
}
