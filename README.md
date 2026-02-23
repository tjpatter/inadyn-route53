# inadyn-route53

An [inadyn](https://github.com/troglobit/inadyn)-compatible Dynamic DNS service that runs as an AWS Lambda function and updates Route53 A records. Compatible with any DDNS client that speaks the DynDNS v2 protocol, including UniFi/UCG-Fiber gateways using their built-in custom DDNS feature.

## How it works

```
UCG-Fiber (inadyn)                        AWS
  GET /nic/update?                  ┌──────────────────┐     ┌────────┐
      hostname=home.example.com     │   API Gateway    │     │        │
      myip=203.0.113.42    ──────►  │   HTTP API (v2)  │────►│ Lambda │──► Route53
  Authorization: Basic ...          └──────────────────┘     │(Python)│    A record
                                                              └────────┘
```

1. Your gateway's DDNS client periodically calls the API Gateway endpoint with the current public IP.
2. API Gateway forwards the request to the Lambda function.
3. The Lambda validates credentials against AWS Secrets Manager.
4. If the IP has changed (or no record exists yet), the Lambda upserts the Route53 A record.
5. All requests — including IP changes over time — are logged to CloudWatch Logs.

## Features

- **DynDNS v2 protocol** — compatible with inadyn and any standard DDNS client
- **API Gateway HTTP API** — clean public HTTPS endpoint; ~$1/million requests beyond the free tier
- **Secrets Manager** — credentials never stored in environment variables or code; cached 5 min in Lambda memory to minimize API calls
- **Least-privilege IAM** — Lambda role is scoped to the specific Route53 hosted zone
- **Creates or updates** — the A record is upserted on first call; the subdomain does not need to exist beforehand
- **Structured CloudWatch logging** — easy to query IP-change history with Log Insights
- **CloudFormation** — fully reproducible deployments; supports multiple independent stacks in the same account

## Architecture

| Component | AWS Service | Notes |
|-----------|-------------|-------|
| HTTP endpoint | API Gateway HTTP API (v2) | Public HTTPS, no auth at the gateway layer (handled in Lambda)|
| Business logic | Lambda (Python 3.12) | Stateless; 128 MB / 30 s timeout |
| Credentials | Secrets Manager | Cached 5 min in Lambda memory |
| DNS records | Route53 | UPSERT A record, configurable TTL |
| Logs | CloudWatch Logs | Configurable retention (default 90 days) |
| Deployment artifact | S3 | Lambda zip uploaded by `cloudformation package` |

## Prerequisites

- AWS CLI v2 configured with credentials that can create IAM roles, Lambda functions, API Gateway APIs, CloudFormation stacks, Secrets Manager secrets, and manage Route53.
- A Route53 **public** hosted zone for your domain.
- `make` (standard on macOS/Linux).

## Deployment

### 1. Clone the repository

```bash
git clone https://github.com/your-username/inadyn-route53.git
cd inadyn-route53
```

### 2. Deploy the CloudFormation stack

```bash
make deploy \
  HOSTED_ZONE_ID=Z1234567890ABCDEF \
  HOSTNAME=home.example.com \
  DDNS_USERNAME=myuser \
  DDNS_PASSWORD=mysecretpassword
```

The Makefile will:
1. Create an S3 bucket for the Lambda deployment artifact (if it does not exist).
2. Zip and upload the Lambda code.
3. Deploy the CloudFormation stack. The variables you specify for DDNS_USERNAME and DDNS_PASSWORD will be stored in Secrets Manager.
4. Print the stack outputs, including the **DdnsServer** value to enter in your DDNS client.

#### Optional variables

| Variable | Default | Description |
|----------|---------|-------------|
| `STACK_NAME` | `inadyn-route53` | CloudFormation stack name. Change this to run multiple independent stacks. |
| `AWS_REGION` | `us-east-1` | AWS region for Lambda, API Gateway, and CloudWatch. |
| `DNS_TTL` | `60` | TTL in seconds for the Route53 A record. |
| `LOG_RETENTION` | `90` | CloudWatch log retention in days. |

#### Deploying multiple instances

To manage more than one hostname, deploy the stack multiple times with different `STACK_NAME` values:

```bash
# Stack for home network
make deploy STACK_NAME=ddns-home HOSTED_ZONE_ID=Z... HOSTNAME=home.example.com ...

# Stack for a second location
make deploy STACK_NAME=ddns-office HOSTED_ZONE_ID=Z... HOSTNAME=office.example.com ...
```

Each stack gets its own Lambda function, API Gateway, IAM role, secret, and log group with no name conflicts.

### 3. Note the stack outputs

After deployment, the Makefile prints a table like:

```
---------------------------------------------------------------------------------------------------------
|  DdnsServer      |  abc123.execute-api.us-east-1.amazonaws.com/nic/update?hostname=%h&myip=%i        |
|  DdnsUpdateUrl   |  https://abc123.execute-api.us-east-1.amazonaws.com/nic/update                    |
|  ManagedHostname |  home.example.com                                                                 |
|  HostedZoneId    |  Z1234567890ABCDEF                                                                |
|  SecretArn       |  arn:aws:secretsmanager:...                                                       |
|  LogGroupName    |  /aws/lambda/inadyn-route53-ddns                                                  |
---------------------------------------------------------------------------------------------------------
```

You can retrieve outputs at any time with:

```bash
make outputs STACK_NAME=inadyn-route53 AWS_REGION=us-east-1
```

## DDNS Client Configuration

### UniFi / UCG-Fiber (Custom DDNS)

In the UniFi console, navigate to **Settings → Internet → WAN → Dynamic DNS** and add a new entry:

| Field | Value |
|-------|-------|
| **Service** | `custom` |
| **Hostname** | `home.example.com` *(your HOSTNAME)* |
| **Username** | `myuser` *(your DDNS_USERNAME)* |
| **Password** | `mysecretpassword` *(your DDNS_PASSWORD)* |
| **Server** | `abc123.execute-api.us-east-1.amazonaws.com/nic/update?hostname=%h&myip=%i` *(DdnsServer output)* |

> **Important:** The UniFi custom DDNS client (inadyn) does not automatically append `/nic/update` to the server hostname — it uses the **Server** field value verbatim as the request path. You must include the full path and query string template in the Server field as shown above. The `%h` and `%i` tokens are substituted by inadyn at runtime with the configured hostname and detected IP address respectively. Also note that the UniFi custom DDNS client automatically parses this field to create both the ddns-server and ddns-path that traditional inadyn client configurations expect.

### Generic inadyn (`inadyn.conf`)

```conf
custom abc123.execute-api.us-east-1.amazonaws.com:1 {
    ssl         = true
    username    = myuser
    password    = mysecretpassword
    hostname    = home.example.com
    ddns-server = abc123.execute-api.us-east-1.amazonaws.com
    ddns-path   = /nic/update?hostname=%h&myip=%i
}
```

### curl (manual test)

Verify the endpoint is working before configuring your gateway:

```bash
curl -u "myuser:mysecretpassword" \
  "https://abc123.execute-api.us-east-1.amazonaws.com/nic/update?hostname=home.example.com&myip=203.0.113.42"
```

Expected responses:

| Response | Meaning |
|----------|---------|
| `good 203.0.113.42` | A record created or updated |
| `nochg 203.0.113.42` | IP unchanged, no update needed |
| `badauth` | Invalid username or password |
| `nohost` | Hostname does not match configuration |
| `notfqdn` | Hostname parameter missing |
| `911` | Server-side error — check CloudWatch Logs |

## Rotating Credentials

Credentials are stored in Secrets Manager and can be rotated without redeploying the stack:

```bash
aws secretsmanager put-secret-value \
  --secret-id "inadyn-route53/ddns-credentials" \
  --secret-string '{"username":"myuser","password":"newpassword"}' \
  --region us-east-1
```

The Lambda caches credentials for 5 minutes, so the old password remains valid briefly after rotation.

## Monitoring

### Viewing logs

```bash
# Stream live logs
aws logs tail /aws/lambda/inadyn-route53-ddns --follow --region us-east-1

# Logs from the last hour
aws logs tail /aws/lambda/inadyn-route53-ddns --since 1h --region us-east-1
```

### Useful CloudWatch Log Insights queries

**IP change history** — see every time your public IP changed:

```
fields @timestamp, @message
| filter @message like "DNS record updated successfully"
| sort @timestamp asc
```

**Authentication failures** — detect unauthorized access attempts:

```
fields @timestamp, @message
| filter @message like "Authentication failed"
| sort @timestamp desc
```

**All requests:**

```
fields @timestamp, @message
| filter @message like "Request received"
| sort @timestamp desc
| limit 100
```

## Security considerations

**Authentication** — HTTP Basic Auth credentials are validated on every request against Secrets Manager (with a 5-minute in-memory cache). Failed attempts are logged but do not affect the DNS record.

**IAM scoping** — The Lambda execution role is restricted to `route53:ChangeResourceRecordSets` and `route53:ListResourceRecordSets` on the specific hosted zone only. Hostname-level validation is enforced at the application layer in the Lambda handler.

**Public endpoint** — The API Gateway endpoint is publicly reachable, which is required for the DDNS client to call it from your home network. This is standard for any DDNS service. AWS Shield Standard provides baseline DDoS protection.

**No secrets in environment variables** — Credentials are fetched from Secrets Manager at runtime and are not visible in the Lambda console or CloudFormation outputs.

**Credential character restriction** — To avoid JSON parsing issues in the CloudFormation template, avoid using `"` (double-quote) or `\` (backslash) in the DDNS username or password. All other printable ASCII characters are supported.

## Updating the Lambda code

After modifying `lambda/handler.py`, redeploy with the same `make deploy` command:

```bash
make deploy \
  HOSTED_ZONE_ID=Z1234567890ABCDEF \
  HOSTNAME=home.example.com \
  DDNS_USERNAME=myuser \
  DDNS_PASSWORD=mysecretpassword
```

CloudFormation detects the new Lambda zip (different S3 key) and updates the function in-place with no downtime.

## Deleting the stack

```bash
make delete STACK_NAME=inadyn-route53 AWS_REGION=us-east-1
```

The CloudWatch log group is retained by default (`DeletionPolicy: Retain`) so your IP-change history is preserved. Delete it manually if desired:

```bash
aws logs delete-log-group \
  --log-group-name /aws/lambda/inadyn-route53-ddns \
  --region us-east-1
```

## Repository structure

```
inadyn-route53/
├── lambda/
│   └── handler.py      # Lambda function (DynDNS v2 handler)
├── template.yaml       # CloudFormation template
├── Makefile            # Deployment automation
└── README.md
```

## License

MIT
