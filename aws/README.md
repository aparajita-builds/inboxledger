# InboxLedger 2.0 on AWS – catching a couple's money leaks

Final project for MSIT 5650 Cloud Computing (Fall 2026, Section 031), UMass Lowell.
The AWS version of [InboxLedger](../) (my Azure project), redesigned to fix the problems I had on Azure.

Each partner forwards order emails to their own address (wife@ / husband@inboxledger.org).
Amazon SES saves the email to S3 → EventBridge → Step Functions → Lambda → DynamoDB, with an SQS retry queue.
The dashboard at https://app.inboxledger.org runs on EC2 Auto Scaling behind an Application Load Balancer with HTTPS.

**Money-leak detection:** the Lambda spots free trials about to turn paid, subscription price increases and return deadlines, sends an instant SNS alert and creates a one-time EventBridge Scheduler reminder before the money is lost. Receipt images or PDFs attached to an email are read with Amazon Textract (Analyze Expense). Detection is rule-based for now, because the account's Amazon Bedrock quota is still 0.

**CI/CD:** GitHub Actions (`.github/workflows/validate.yml`) checks the code, JSON files and CloudFormation template on every push, then deploys the monitoring stack (`cloudformation/inboxledger-monitoring.yaml`) to AWS. It logs in with OpenID Connect and the role `inboxledger-github-deploy` (`iam/inboxledger-github-deploy.json` + `iam/inboxledger-github-deploy-trust.json`), so no AWS access keys are stored in GitHub. The trust policy uses GitHub's newer subject format with owner and repository IDs (`repo:OWNER@ID/REPO@ID:ref:refs/heads/main`).

## Folders
| Folder | What's inside |
|---|---|
| `lambda/` | `email_reader.py` – reads an email, saves the purchase, catches trials and price increases, schedules reminders, reads receipts with Textract |
| `stepfunctions/` | The workflow definition (retries, choice with MoneyLeakFound branch, retry queue) |
| `eventbridge/` | Event pattern that starts the workflow for new emails |
| `iam/` | Least-privilege policies for the Lambda function and the web servers |
| `s3/` | Bucket policy that lets only SES save emails |
| `ec2/` | Startup script for the dashboard servers |
| `cloudformation/` | Infrastructure template (written from scratch) |
| `.github/workflows/` | GitHub Actions pipeline |

`ACCOUNT_ID` and `KEY_ID` are placeholders – no account IDs, keys or secrets are stored in this repository.

Main services: SES, Route 53, S3, EventBridge, Step Functions, Lambda, SQS, DynamoDB, KMS, Secrets Manager, Textract, EventBridge Scheduler, SNS, VPC endpoints, EC2 Auto Scaling, ALB, ACM, Cognito, WAF, CloudFront, CloudWatch, X-Ray, AWS Backup, GuardDuty, Security Hub, AWS Config, Budgets, CloudFormation, GitHub Actions.

Code written with help from Claude (Anthropic); deployed, tested and documented by me.
