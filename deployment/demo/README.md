# Interview demo session

One temporary EKS node hosts the web app, API, private service API, reimbursement
service and serial worker. CloudFront supplies HTTPS through an internal NLB.
Cognito handles sign-in, EKS Pod Identity supplies scoped credentials, and
GuardDuty scans versioned S3 uploads before the isolated parser can read them.

The session creates separate database schemas and employee/approver accounts.
Credentials and generated manifests stay in ignored `local/aws-demo/` files.
The worker uses Amazon Bedrock for policy answers and draft preparation.
Employees review submissions; designated approvers make the approval decision.

## Start a session

For access that stays online until the operator stops it, use
`session.py prepare --keep-running` instead of `session.py prepare` below.
This mode has no scheduled teardown.

Use the repository Python environment with boto3, the AWS CLI, kubectl and Docker.
Run the following from the repository root, with one build or validation at a
time. Tests stay serial and use no more than two workers.

```powershell
& backend/.venv/Scripts/python.exe deployment/demo/session.py prepare
& backend/.venv/Scripts/python.exe deployment/demo/session.py up
& backend/.venv/Scripts/python.exe deployment/demo/bootstrap.py database
& deployment/demo/package.ps1 -Build
& backend/.venv/Scripts/python.exe deployment/demo/session.py status
```

Once the AWS stack is ready:

```powershell
& backend/.venv/Scripts/python.exe deployment/demo/bootstrap.py configure
& backend/.venv/Scripts/python.exe deployment/demo/activate.py
& backend/.venv/Scripts/python.exe deployment/demo/seed.py
```

Read the URL and demo sign-in details from `local/aws-demo/demo-access.txt`.
On the next session, reuse the locally retained images by omitting `-Build`.
Archive the previous ignored session folder after teardown before preparing a
new session. Sign-in details and the HTTPS URL are generated for each session.

## Cost and teardown

The test target is US$3. The environment has one on-demand node, no NAT gateway,
disabled CloudFront caching for application traffic and an AWS-side expiry
watchdog. The watchdog starts cleanup after 90 minutes, including if the local
operator process disconnects. Cost Explorer is delayed; track elapsed resource
time alongside the billing console.

`--keep-running` keeps the environment online until `session.py down` is called.
The short-test budget and expiry apply to the default timed mode.

## Restore the starting dataset

Capture a clean baseline once after seeding with `python deployment/demo/reset.py
--capture`. Restore it with `python deployment/demo/reset.py`, or open
`deployment/demo/Reset-Demo.cmd` on Windows. The URL, account passwords, company,
trip dates and scenario stay the same. Conversations, drafts, claims and their
processing history return to their starting state. Sign in again after reset.

The reset acts only on this session's isolated schemas and versioned upload
prefix. Keep one operator validation running at a time; test files remain serial.

See the [simple Indonesian scenario](SCENARIO_ID.md).

```powershell
& backend/.venv/Scripts/python.exe deployment/demo/session.py down
```

After the application stack has been deleted, remove the owned database schemas
and the session's `-control` CloudFormation stack:

```powershell
& backend/.venv/Scripts/python.exe deployment/demo/cleanup_database.py
$demo = Get-Content local/aws-demo/session.json -Raw | ConvertFrom-Json
aws cloudformation delete-stack --region $demo.region --stack-name "$($demo.name)-control"
```

The controller must remain until the application stack finishes deleting because
it owns the CloudFormation execution role. Existing project resources are outside
the session's ownership scope.
