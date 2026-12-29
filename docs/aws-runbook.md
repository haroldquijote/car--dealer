# AWS runbook (Free plan: EC2 + RDS via Terraform)

What this creates in the AWS account (region `ap-northeast-1`, Tokyo):

- VPC `10.20.0.0/16` with one public subnet (web host) and two private subnets (RDS)
- EC2 `t4g.micro` (ARM, Amazon Linux 2023) running Docker + Docker Compose
- RDS PostgreSQL 17 `db.t4g.micro`, 20 GB, private (only reachable from the web host)
- ECR repository `car-dealer` (last 5 images kept, scan on push)
- Private S3 bucket for car photos
- SSM parameters `/car-dealer/*` holding the secret key, DB password, DB host, DB name/user, `ALLOWED_HOSTS`, `WEB_IMAGE`
- IAM: EC2 role (SSM + ECR pull + read its parameters), GitHub OIDC roles for CI build (ECR push) and CI deploy (SSM SendCommand to the one instance)
- AWS Budget `$40/month` with email alerts at 50% actual and 100% forecasted
- Cloudflare quick tunnel (`*.trycloudflare.com`) for a temporary HTTPS URL, started on boot by `cloudflared-quick.service`

No SSH port is open. Access is through SSM Session Manager and deployments go
through SSM SendCommand from GitHub Actions.

## Prerequisites

- AWS CLI signed in with `aws login` (new AWS signup accounts use browser login
  instead of access keys; credentials refresh automatically)
- Terraform installed
- The GitHub repo `haroldquijote/car--dealer` must stay readable by CI

If `aws sts get-caller-identity` fails with an expired session, run `aws login`
again in a normal PowerShell window.

## 1. Configure and apply

```powershell
cd infra\terraform
Copy-Item terraform.tfvars.example terraform.tfvars   # first time only
# Edit terraform.tfvars: set budget_email
terraform init
terraform validate
terraform plan
terraform apply
```

`terraform apply` takes several minutes (RDS is the slow part). Everything is
tagged `Project=car-dealer`, `ManagedBy=terraform`.

Local Terraform state (`terraform.tfstate`) stays on this machine and is
gitignored. Do not delete it; it is the only mapping of what Terraform created.

A change to the boot script (`user_data.sh.tftpl`) makes the next apply replace
the web host. Photos (S3) and data (RDS) survive; the instance ID and tunnel URL
change, so update `AWS_EC2_INSTANCE_ID` in GitHub and run the workflow again.

After `terraform destroy`, set `AWS_DEPLOY_ENABLED` to `false` in GitHub until
you apply again, or pushes to `main` fail at the AWS steps.

## 2. Set GitHub Actions repository variables

Read the values:

```powershell
terraform output github_actions_variables
```

Open the repo: Settings -> Secrets and variables -> Actions -> **Variables**
tab -> New repository variable, and add all six:

| Variable | Value |
|---|---|
| `AWS_DEPLOY_ENABLED` | `true` |
| `AWS_REGION` | `ap-northeast-1` |
| `AWS_BUILD_ROLE_ARN` | build role ARN from output |
| `AWS_DEPLOY_ROLE_ARN` | deploy role ARN from output |
| `AWS_EC2_INSTANCE_ID` | EC2 instance id from output |
| `AWS_ECR_REPOSITORY` | ECR repo URL (without tag) from output |

Until `AWS_DEPLOY_ENABLED` is set, CI still builds to GHCR and the AWS steps are
skipped. Leave `DEPLOY_ENABLED` unset unless a self-hosted runner is used.

## 3. Deploy

Push to `main` (or run the workflow manually: Actions -> CI -> Run workflow).
The workflow does:

1. `lint` and `test` (unchanged)
2. `build`: push image to GHCR, then assume the build role and push the same
   image to ECR tagged `latest` and `<commit-sha>`
3. `deploy-aws`: assume the deploy role and send an SSM Run Command to the host
   that pulls the repo, sets `WEB_IMAGE` to `<ECR repo>:<commit-sha>` in `.env`,
   logs Docker in to ECR, and runs `docker compose -f docker-compose.aws.yml up -d`

The first deploy can take a minute or two; the host bootstraps Docker, pulls the
image, and runs migrations through the container entrypoint.

## 4. Smoke test

Open a shell on the host without SSH:

```powershell
aws ssm start-session --target <instance-id> --region ap-northeast-1
```

Or run one-off commands from your machine with `aws ssm send-command`. Example
commands on the host:

```bash
cd /opt/car-dealer
docker compose -f docker-compose.aws.yml ps
curl -fsS http://localhost:8000/healthz/
docker compose -f docker-compose.aws.yml exec web python manage.py seed_demo --reset
docker compose -f docker-compose.aws.yml exec web python manage.py refresh_analytics
docker compose -f docker-compose.aws.yml exec web python manage.py createsuperuser
journalctl -u cloudflared-quick -o cat | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -1
```

Open the printed `https://....trycloudflare.com` URL and sign in. The quick
tunnel URL changes on every host reboot or `cloudflared-quick` restart; the
journal command above always prints the current one.

Through the HTTPS tunnel the login CSRF/session cookies work because
`DJANGO_SECURE_COOKIES=true` is set on the host. `ALLOWED_HOSTS=*` accepts the
random tunnel hostname.

If `seed_demo` or `createsuperuser` fails with a database error right after
apply, wait a minute for the initial `migrate` run to finish, or check
`docker compose -f docker-compose.aws.yml logs web`.

## 5. Useful commands

```powershell
# Current tunnel URL (through SSM)
aws ssm send-command --region ap-northeast-1 --instance-ids <instance-id> `
  --document-name AWS-RunShellScript `
  --parameters 'commands=["journalctl -u cloudflared-quick -o cat | grep -oE \"https://[a-z0-9-]+\\.trycloudflare\\.com\" | tail -1"]' `
  --query Command.CommandId --output text

# Read the result of a command
aws ssm get-command-invocation --region ap-northeast-1 --command-id <command-id> --instance-id <instance-id>

# RDS endpoint and host public IP
terraform output rds_endpoint
terraform output ec2_public_ip
```

## 6. Costs and safety

The account is on the new AWS Free plan: usage draws from Free-plan credits
($100, plus up to $100 more for some onboarding actions). The account closes
when the credits run out or six months after it was created, **whichever comes
first, even if it is in use**. AWS keeps the content for 90 days, but getting it
back means upgrading to the paid plan, so save anything you need before then.
Check the plan, credits and end date at any time:

```powershell
aws freetier get-account-plan-state --region us-east-1
```

Never choose **Upgrade plan**. Joining AWS Organizations, setting up Control
Tower, joining the AWS Partner Network and similar steps upgrade the account
automatically. The Terraform configuration stays small on purpose:

- EC2 `t4g.micro` + 10 GB gp3
- RDS `db.t4g.micro`, 20 GB gp3, single-AZ, 1-day backup retention
- ECR with a 5-image lifecycle policy
- Budget alerts at 50% actual and 100% forecasted of `$40/month`

Running continuously costs about **$33 a month** (Tokyo on-demand prices,
checked 2026-12-30): RDS instance $18, EC2 $8, public IPv4 $4, database storage
$3, host disk $1. S3 and ECR add cents. At that rate $160 of credits lasts under
five months, and the account closes when they run out. **Apply when you need the
demo and destroy afterwards.** A week of running costs about $8. No NAT gateway, load balancer, or multi-AZ database is
created.

## 7. Day-two operations

Run these on the host, in `/opt/car-dealer`.

**Car photos** are stored in the private S3 bucket (`terraform output
media_bucket`). Pages use signed links that expire after 10 minutes.
`terraform destroy` deletes the bucket and its photos.

**Reporting pipeline:** `car-dealer-pipeline.timer` runs it at 18:00 UTC. Run it
once after the first deploy so the reports page is not empty.

```bash
docker compose -f docker-compose.aws.yml exec web python manage.py refresh_analytics
systemctl list-timers car-dealer-pipeline.timer
journalctl -u car-dealer-pipeline -n 30
```

Failed runs are listed in the admin under *Pipeline runs*.

**Error reporting:** create a Sentry project (the free developer plan is enough),
put its DSN in `terraform.tfvars` as `sentry_dsn`, and apply. No request or
customer data is sent. Send a test event with:

```bash
docker compose -f docker-compose.aws.yml exec web python manage.py shell -c \
  "import sentry_sdk; sentry_sdk.capture_message('test'); sentry_sdk.flush()"
```

**Restore drill:** proves the database can be restored, without changing it.

```bash
bash scripts/restore_drill.sh
```

## 8. Destroy (stop using credits)

```powershell
cd infra\terraform
terraform destroy
```

`rds.tf` has `deletion_protection = false` and `skip_final_snapshot = true` so
destroy completes without manual steps. Destroy removes the VPC, EC2, RDS, ECR
images, SSM parameters, IAM roles, and the budget. Also remove the six GitHub
repository variables or set `AWS_DEPLOY_ENABLED` to `false`/delete it, otherwise
`deploy-aws` will fail. The local `terraform.tfstate` is left behind (gitignored).

## 9. Troubleshooting

- **`terraform apply` fails on budget**: the account's IAM role may need the
  budget tags or email confirmed; check the error and re-run `terraform apply`.
- **`Configure AWS credentials (OIDC)` fails with `Not authorized to perform
  sts:AssumeRoleWithWebIdentity`**: the token's subject claim does not match the
  role trust policy. Newer GitHub repos use immutable IDs in the subject, e.g.
  `repo:haroldquijote@244132612/car--dealer@1516436432:ref:refs/heads/main`. Check
  the actual value in CloudTrail (`AssumeRoleWithWebIdentity` event's
  `userIdentity.userName`), set it in `github_oidc_subject`, and re-run
  `terraform apply`.
- **`deploy-aws` fails with `AccessDenied`**: `AWS_DEPLOY_ROLE_ARN` or
  `AWS_EC2_INSTANCE_ID` mismatch; re-copy from `terraform output`.
- **`deploy-aws` fails with `TargetNotConnected` or command pending**: the EC2
  instance is still booting or its instance profile is not attached. Wait a few
  minutes and re-run the workflow; check the instance state in the console.
- **`docker compose pull` fails on the host with auth error**: the deploy script
  logs in to ECR with the host's instance profile; confirm the repo URL in
  `.env` (`WEB_IMAGE`) uses the ECR URL from `terraform output`, not GHCR.
- **Host logs `no matching manifest for linux/arm64/v8`**: the image in ECR was
  built for the wrong CPU architecture. The EC2 host is ARM (`t4g.micro`), so the
  CI ECR build must use `platforms: linux/arm64` (with QEMU); check the `build`
  job definition in `.github/workflows/ci.yml`.
- **`/healthz/` returns 502 through the tunnel**: the web container is still
  starting or unhealthy; run `docker compose -f docker-compose.aws.yml ps` and
  `logs web` on the host.
- **Login fails with CSRF error on the tunnel**: make sure `.env` on the host has
  `DJANGO_SECURE_COOKIES=true` and `ALLOWED_HOSTS=*`, then restart web:
  `docker compose -f docker-compose.aws.yml up -d --force-recreate`.
- **Tunnel URL prints nothing**: `cloudflared-quick` is still connecting; run
  `journalctl -u cloudflared-quick -n 50` and retry the grep command.
