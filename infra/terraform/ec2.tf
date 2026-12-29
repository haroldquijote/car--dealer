data "aws_ssm_parameter" "al2023_arm64" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

resource "aws_instance" "app" {
  ami                         = data.aws_ssm_parameter.al2023_arm64.value
  instance_type               = var.instance_type
  subnet_id                   = aws_subnet.public.id
  vpc_security_group_ids      = [aws_security_group.web.id]
  iam_instance_profile        = aws_iam_instance_profile.ec2.name
  associate_public_ip_address = true

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    project_name      = local.name
    aws_region        = var.aws_region
    github_repository = var.github_repository
  })

  user_data_replace_on_change = true

  # The boot script reads these, so they must exist first.
  depends_on = [
    aws_ssm_parameter.secret_key,
    aws_ssm_parameter.db_password,
    aws_ssm_parameter.db_host, # waits for the database, which takes minutes
    aws_ssm_parameter.db_name,
    aws_ssm_parameter.db_user,
    aws_ssm_parameter.allowed_hosts,
    aws_ssm_parameter.web_image,
    aws_ssm_parameter.media_bucket,
    aws_ssm_parameter.sentry_dsn,
    aws_iam_role_policy.ec2_runtime,
  ]

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
    # 2 hops lets the app container use the instance role to reach S3.
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 10
    encrypted   = true
  }

  tags = { Name = "${local.name}-web" }
}
