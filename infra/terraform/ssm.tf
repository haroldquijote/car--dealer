resource "random_password" "secret_key" {
  length  = 50
  special = false
}

resource "random_password" "db" {
  length  = 32
  special = false
}

resource "aws_ssm_parameter" "secret_key" {
  name  = "/${local.name}/SECRET_KEY"
  type  = "SecureString"
  value = random_password.secret_key.result
}

resource "aws_ssm_parameter" "db_password" {
  name  = "/${local.name}/DB_PASSWORD"
  type  = "SecureString"
  value = random_password.db.result
}

resource "aws_ssm_parameter" "db_host" {
  name  = "/${local.name}/DB_HOST"
  type  = "String"
  value = aws_db_instance.db.address
}

resource "aws_ssm_parameter" "db_name" {
  name  = "/${local.name}/DB_NAME"
  type  = "String"
  value = var.db_name
}

resource "aws_ssm_parameter" "db_user" {
  name  = "/${local.name}/DB_USER"
  type  = "String"
  value = var.db_username
}

resource "aws_ssm_parameter" "allowed_hosts" {
  name  = "/${local.name}/ALLOWED_HOSTS"
  type  = "String"
  value = var.allowed_hosts
}

resource "aws_ssm_parameter" "web_image" {
  name  = "/${local.name}/WEB_IMAGE"
  type  = "String"
  value = "${aws_ecr_repository.app.repository_url}:latest"
}

resource "aws_ssm_parameter" "sentry_dsn" {
  count = nonsensitive(var.sentry_dsn) == "" ? 0 : 1

  name  = "/${local.name}/SENTRY_DSN"
  type  = "SecureString"
  value = var.sentry_dsn
}

resource "aws_ssm_parameter" "media_bucket" {
  name  = "/${local.name}/MEDIA_BUCKET"
  type  = "String"
  value = aws_s3_bucket.media.bucket
}
