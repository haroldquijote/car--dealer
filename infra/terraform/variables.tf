variable "aws_region" {
  description = "AWS region for the project (fixed by the new AWS signup project)."
  type        = string
  default     = "ap-northeast-1"
}

variable "project_name" {
  description = "Name prefix for all resources."
  type        = string
  default     = "car-dealer"
}

variable "github_repository" {
  description = "GitHub repository allowed to assume the CI/CD roles (owner/name)."
  type        = string
  default     = "haroldquijote/car--dealer"
}

variable "instance_type" {
  description = "EC2 instance type for the web host (ARM)."
  type        = string
  default     = "t4g.micro"
}

variable "db_instance_class" {
  description = "RDS instance class."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_name" {
  description = "PostgreSQL database name."
  type        = string
  default     = "car_dealer"
}

variable "db_username" {
  description = "PostgreSQL master username."
  type        = string
  default     = "car_dealer"
}

variable "db_allocated_storage" {
  description = "RDS storage size in GB."
  type        = number
  default     = 20
}

variable "allowed_hosts" {
  description = "Django ALLOWED_HOSTS. '*' is for the temporary quick-tunnel demo; set your hostname with a custom domain."
  type        = string
  default     = "*"
}

variable "budget_limit_usd" {
  description = "Monthly AWS Budget limit in USD for alerting (usage is drawn from Free-plan credits)."
  type        = string
  default     = "40"
}

variable "budget_email" {
  description = "Email address that receives AWS Budget alerts."
  type        = string
}
