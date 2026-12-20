# OCI capacity monitor

A one-shot Python monitor for OCI Always Free compute capacity. It makes one capacity-report request per availability domain and exits. It never creates a VM, runs Terraform, reserves capacity, or changes your OCI infrastructure.

Checks five Ampere A1 configurations (1 OCPU with 2, 4 and 6 GB; 2 OCPUs with 8 and 12 GB) and AMD E2 Micro. Logs each result, sends an optional Slack notification whenever a report says AVAILABLE, and returns a nonzero exit code for failed/incomplete reports or notification delivery failures.

## Local test in WSL

Use Python 3.12 or another supported version and your existing ~/.oci/config (DEFAULT profile). No need to copy credentials into this repo.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python monitor.py
```

Unit tests (no cloud requests): `python -m unittest discover -s tests -v`.

## Credentials

Prefer a dedicated OCI IAM user with its own API signing key, rather than uploading an administrator credential to a third-party host. Give its group only the permission to create capacity reports (this operation does not allocate infrastructure). In a root tenancy policy, the documented grant is:

```text
Allow group CapacityMonitors to manage compute-capacity-reports in tenancy
```

For an identity-domain group outside the default domain, qualify the group name with the domain as OCI requires. The account must also be able to list availability domains (normally available to authenticated users; verify with the local dry run). Do not grant instance-management rights. Regenerate the API signing key if it is ever exposed. Never commit your private key or actual .env.

Add the following to Render's Environment settings (from the dedicated user's OCI API key config):
- OCI_USER_OCID = user
- OCI_TENANCY_OCID = tenancy
- OCI_FINGERPRINT = fingerprint
- OCI_REGION = your home region (default in Blueprint: eu-frankfurt-1)
- OCI_PRIVATE_KEY_B64 = output of `base64 -w0 ~/.oci/oci_api_key.pem` (use the actual key path)
- OCI_KEY_PASSPHRASE = only if the key is encrypted

Base64 is not encryption. Treat that value exactly like the private key. Paste it directly into Render's secret environment field, not into GitHub or chat. Alternatively use the local config when running in WSL.

## Slack alert setup

Create or reuse an incoming Slack webhook. Set SLACK_WEBHOOK_URL to the full working HTTPS webhook URL in Render's Environment settings. Never commit it, even in a private repo.

If it is not configured, results are visible only in Render logs. With Slack configured, the monitor sends one message per run containing all available configurations. Alerts repeat on subsequent available runs: Render cron jobs do not have persistent disks. Suspend the cron job after successfully provisioning.

Test the notification from WSL using your existing environment variable:

```bash
export SLACK_WEBHOOK_URL
python monitor.py --test-notification
```

This sends a single test message without contacting OCI. It requires the webhook to already be set in your shell.

## Deploy on Render

Connect the GitHub repository through New > Blueprint (uses render.yaml). Review the bill before confirming; Render cron jobs have a minimum charge of $1 per service per month, with additional execution time billed as applicable.

Alternatively create New > Cron Job, select the repository, and configure:
- Language: Python
- Region: Frankfurt
- Compute: 0.5 CPU / 512 MB
- Schedule: `*/5 * * * *` (UTC)
- Build command: `pip install -r requirements.txt`
- Command: `python -u monitor.py`

Add credential and Slack webhook variables in Environment. Deploy, then use Runs > Trigger Run to test. No web server or Docker image is required. Do not start a second cron service if you already created it through the Blueprint.

If any result is AVAILABLE, use the matching AD and shape in your Terraform configuration; review the plan and apply manually. A capacity report is a snapshot, not a reservation or guarantee of free-tier eligibility. Stay within your actual remaining Always Free quota. No provisioning is performed by this monitor.

Official references:
- https://docs.oracle.com/en-us/iaas/tools/python-sdk-examples/latest/core/create_compute_capacity_report.py.html
- https://docs.oracle.com/en-us/iaas/Content/Identity/Reference/corepolicyreference.htm
- https://render.com/docs/cronjobs
- https://render.com/docs/blueprint-spec
- https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/
