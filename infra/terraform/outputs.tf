output "aws_account_id" {
  value = local.account_id
}

output "aws_region" {
  value = var.aws_region
}

output "ec2_instance_id" {
  value = aws_instance.app.id
}

output "ec2_public_ip" {
  value = aws_instance.app.public_ip
}

output "ecr_repository_url" {
  value = aws_ecr_repository.app.repository_url
}

output "rds_endpoint" {
  value = aws_db_instance.db.address
}

output "ssm_start_session" {
  description = "Open an interactive shell on the web host (SSM Session Manager)."
  value       = "aws ssm start-session --target ${aws_instance.app.id} --region ${var.aws_region}"
}

output "quick_tunnel_url_command" {
  description = "Run on the host to print the current trycloudflare.com URL."
  value       = "journalctl -u cloudflared-quick -o cat | grep -oE 'https://[a-z0-9-]+\\.trycloudflare\\.com' | tail -1"
}

output "github_actions_variables" {
  description = "Copy each value into GitHub repo Settings -> Secrets and variables -> Actions -> Variables."
  value = {
    AWS_DEPLOY_ENABLED  = "true"
    AWS_REGION          = var.aws_region
    AWS_BUILD_ROLE_ARN  = aws_iam_role.ci_build.arn
    AWS_DEPLOY_ROLE_ARN = aws_iam_role.ci_deploy.arn
    AWS_EC2_INSTANCE_ID = aws_instance.app.id
    AWS_ECR_REPOSITORY  = aws_ecr_repository.app.repository_url
  }
}

output "media_bucket" {
  value = aws_s3_bucket.media.bucket
}
