# Northstar Lambda MicroVM lifecycle smoke test

This is a London (`eu-west-2`) lifecycle smoke test for a later Northstar increment under [ADR-002](../docs/adr-002-software-factory-trust-boundaries-and-separation-of-duties.md). AWS officially added London in November 2026. The smoke image starts a non-root placeholder process. Agent execution, candidate transfer and result retrieval require a separately approved integration. [AWS regional announcement](https://aws.amazon.com/about-aws/whats-new/2026/11/aws-lambda-microvms-7-regions/)

## Design and security boundaries

- Terraform manages the dedicated S3 bucket, build role, seven-day CloudWatch build log group and versioned MicroVM image. S3 blocks public access, disables ACLs, uses SSE-S3 and denies plaintext transport for non-service principals. The package key is its SHA-256. Terraform compares the ZIP to the independently approved digest, submits the reviewed bytes as plan content, requests an S3 SHA-256 checksum, and checks the returned checksum. The bucket denies package mutation by identities other than the approved publisher role. AWS consumes a plain S3 URI, so the publisher and bucket-policy administrators must remain trusted and must freeze changes to that key while the image is built. The controller launches the exact published image version with the AWS CLI, which exposes the 1,800-second service deadline absent from the Terraform MicroVM resource. The provider pin uses the `ARM_64` enum and does not expose the latest qualified connector ARN. Fetch the qualified connector version through Lambda Core. Keep the package digest, S3 object version, managed base version and image ARN/version in the release record. [Terraform image resource](https://registry.terraform.io/providers/hashicorp/aws/6.63.0/docs/resources/lambdamicrovms_image) · [Terraform MicroVM resource](https://registry.terraform.io/providers/hashicorp/aws/6.63.0/docs/resources/lambdamicrovms_microvm) · [AWS RunMicrovm](https://docs.aws.amazon.com/cli/latest/reference/lambda-microvms/run-microvm.html)
- The deterministic ZIP contains a single Dockerfile with an approved immutable ARM64 container manifest digest and no dependency installs. The AWS-managed AL2023 MicroVM base is pinned separately to version 4. AWS can retire or recall that base. The reproducibility claim covers the package and declared inputs. AWS controls the resulting snapshot bytes and lifecycle. Update pins through reviewed changes. [AWS image build and patching](https://docs.aws.amazon.com/lambda/latest/dg/microvms-images.html) · [Base image release notes](https://docs.aws.amazon.com/lambda/latest/dg/microvms-base-image-release-notes.html)
- The Lambda build role can read the current package object and write only to the named log group. The trusted builder needs `iam:PassRole` limited to this role for `lambda.amazonaws.com`. AWS documents service-principal trust. Verify support before adding source conditions to that trust. The public base-image pull uses AWS's default build network, so only the reviewed smoke package can be built by this stack. Do not build candidate Dockerfiles with the build role. [AWS security and permissions](https://docs.aws.amazon.com/lambda/latest/dg/microvms-security.html)
- The runtime selects `NO_INGRESS` and an explicitly versioned, same-account London VPC egress connector. Connector version pinning fixes the connector configuration and leaves subnet routes, security group rules and DNS policy under the network owner's control. Enable the dedicated network with `create_isolated_network = true`, or supply an approved external connector with the default configuration. [AWS networking](https://docs.aws.amazon.com/lambda/latest/dg/microvms-networking.html)
- AWS requires a runtime execution role to forward guest stdout and stderr to CloudWatch. The pilot omits that role, configures build logs only, and uses MicroVM API state and an independent CloudTrail data-event export for lifecycle evidence. RunMicrovm and TerminateMicrovm are CloudTrail data events and require an explicit selector. The management-event history does not contain them. Runtime CloudWatch logs require a human-approved change to the role-free baseline. [AWS monitoring](https://docs.aws.amazon.com/lambda/latest/dg/microvms-monitoring.html)
- Keep the Terraform state, operator and controller credentials, protected acceptance tests/fixtures, verification configuration, and delivery authority outside the guest. This package contains no credentials, repository checkout, or acceptance tests. Restrict AWS launch permissions to the trusted controller, using the approved connector and image, with no role passing, shell tokens, or suspend/resume in that identity. Controller policy must serialize launches, limit retries and spending, and record image/version, package hash, candidate revision when applicable, VM ID and termination. Treat any future guest output as untrusted. Independent verification must bind evidence to the candidate revision, and the controller must block delivery on missing, stale or failed evidence. This pilot supplies no factory acceptance or merge gate. [AWS IAM actions](https://docs.aws.amazon.com/service-authorization/latest/reference/list_lambda.html)

## Restricted egress and the first smoke test

AWS documents public internet egress by default and a customer-managed VPC egress connector for restrictions. The documented `NO_INGRESS` connector affects inbound connections only. AWS publishes no equivalent managed deny-all egress connector or destination allowlist for direct internet egress. Omitting the egress list or sending an empty list cannot be relied on to deny traffic. Guest settings and Codex tool permissions are separate from the cloud network boundary. A pre-existing connector is optional because the network owner can create one. A VPC connector is required for the documented network-side controls. [AWS networking](https://docs.aws.amazon.com/lambda/latest/dg/microvms-networking.html) · [RunMicrovm API](https://docs.aws.amazon.com/lambda/latest/microvm-api/API_RunMicrovm.html)

**Recommendation.** Run one role-free VM from the existing reviewed ARM64 smoke package, with `NO_INGRESS`, a version-pinned IPv4 deny-by-default connector, a 1,800-second idle threshold and service deadline, zero suspended retention, and auto-resume disabled. Confirm the VM reaches `RUNNING`, observe service-driven termination if testing the deadline, and export build logs and control-plane evidence before teardown. Use one build, one run token, and one launch. The placeholder has no network probe or runtime log path, so this establishes lifecycle behavior and validates network configuration by inspection. A separate, independently approved probe is needed to establish network enforcement empirically.

### Dedicated network configuration

Set `create_isolated_network = true` to provision the dedicated London VPC, one private IPv4 subnet, a local-only route table, a security group with empty ingress and egress rules, and a MicroVM-only VPC connector. The dedicated VPC uses `10.240.0.0/24` and the subnet uses `10.240.0.0/28`. The topology has no internet gateway, NAT, public IP, IPv6, peering, endpoints or attached workloads. Terraform removes AWS's initial allow-all egress rule from the dedicated security group before creating the connector. The connector operator role is separate from the image build role and the role-free guest. It can create ENIs only with this subnet and security group and can tag Lambda-managed connector ENIs in the approved account and region. The deployer needs scoped permission to pass this role to `network-connectors.lambda.amazonaws.com`. [AWS connector configuration](https://docs.aws.amazon.com/lambda/latest/dg/microvms-networking.html) · [Terraform security groups](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/security_group)

**DNS assessment.** Security groups and network ACLs cannot filter AmazonProvidedDNS. The dedicated VPC disables `enable_dns_support` to disable that VPC resolver path and sets `enable_dns_hostnames` to false. The subnet leaves DNS64 disabled. The stack adds no custom resolver or forwarding, and the security group and route table restrict ordinary network traffic, including direct DNS and DNS over HTTPS. Resolver DNS Firewall is unnecessary for this configuration. Verify DNS from the actual MicroVM before treating this as a verified isolation boundary. The placeholder cannot test guest reachability, including any Lambda-managed or link-local paths outside the VPC controls. The smoke test is limited to the reviewed inert image. [AWS VPC DNS attributes and limits](https://docs.aws.amazon.com/vpc/latest/userguide/AmazonDNS-concepts.html)

## Codex executor authentication

OpenAI hosts the Agents API harness. For a separate integration smoke test, prefer application-managed provisioning and one self-hosted session with one executor. The controller opens the event stream and keeps its application key (`OPENAI_API_KEY`) outside the VM. The application key needs `api.agents.read`, `api.agents.write`, and `api.responses.write`. Add Vault permissions only if the application manages Vaults. An application-managed run needs no webhook signing secret, API Gateway or launcher Lambda. [OpenAI self-hosted sandboxes](https://developers.openai.com/api/docs/guides/agents-api/environments/self-hosted) · [OpenAI AWS setup](https://developers.openai.com/api/docs/guides/agents-api/environments/providers/aws)

Create a separate environment key on the OpenAI platform's Agents tab with all other permissions set to None. Its organization, project and owning user or service account must match those of the session. Provisioning refers to the key as `OPENAI_EXECUTOR_API_KEY`. The executor reads the value as `CODEX_API_KEY`. The key only connects environments and agent-generated code can read it. Rotate or revoke it when needed and keep it out of images, source and logs. The environment ID and URL are connection inputs, and the URL is passed through unchanged, including on reconnect. [OpenAI self-hosted authentication](https://developers.openai.com/api/docs/guides/agents-api/environments/self-hosted#authentication) · [OpenAI sandbox security](https://developers.openai.com/api/docs/guides/agents-api/environments/security)

For the documented AWS implementation, pass only the secret ARN and the session's `environment.id` and `environment.remote_url` in `runHookPayload`. The `/run` hook retrieves the key with `secretsmanager:GetSecretValue` on that one secret and sets `CODEX_API_KEY` for the executor process. Add scoped `kms:Decrypt` only for a customer-managed key. It starts the pinned `codex exec-server` with `--environment-id` and `--remote`. Allow outbound HTTPS to `api.openai.com` for registration, outbound secure WebSocket to `codex-cloud-environments.chatgpt.com` for work, and connectivity to the regional Secrets Manager endpoint for secret retrieval. Keep ingress disabled unless a separate artifact path requires it. Wait for `agent.session.environment.connected` before submitting the synthetic task. [OpenAI AWS setup](https://developers.openai.com/api/docs/guides/agents-api/environments/providers/aws) · [OpenAI network requirements](https://developers.openai.com/api/docs/guides/agents-api/environments/self-hosted#network-access)

OpenAI's generic executor contract requires the environment key and outbound access. AWS IAM is required by the documented Secrets Manager delivery pattern and by CloudWatch guest log delivery. The initial closed-network, role-free smoke cannot exercise either path. Approve the AWS runtime identity, controlled egress and model spend separately before attempting the Codex smoke. Keep package and session secrets out of Terraform state and snapshots. [AWS OpenAI integration](https://docs.aws.amazon.com/lambda/latest/dg/microvms-integrations-openai-agents-api.html) · [AWS monitoring](https://docs.aws.amazon.com/lambda/latest/dg/microvms-monitoring.html)

## Staged operator workflow

Run these commands only during a future authorised deployment, from `infrastructure/` in one protected controller checkout. Use Terraform 1.5+, AWS CLI v2, Python 3, jq and shasum. Keep Terraform state, the launcher, approval files and evidence off agent-accessible storage. The publisher, launcher session and independent audit identity are separate. Use a new protected checkout and state for any separately approved experiment.

The reviewer issues **one approval per stage** in a protected directory outside the checkout. Each receipt contains the stage name, SHA-256 of its review artifact, and reviewer identity. The reviewer can use this shell function *after* reviewing the artifact and its acceptance criteria. Set `APPROVAL_DIR` to that directory and `APPROVER_ID` to the accountable reviewer's identity. The operator needs read access to the receipts. Local JSON is an integrity binding, and the reviewer-controlled directory and identity supply the authorization.

```bash
issue_approval() {
  local stage="$1" artifact="$2" hash
  hash=$(shasum -a 256 "$artifact" | cut -d ' ' -f 1) || return 1
  jq -n --arg stage "$stage" --arg sha256 "$hash" --arg approvedBy "$APPROVER_ID" \
    '{stage:$stage, sha256:$sha256, approvedBy:$approvedBy}' > "$APPROVAL_DIR/$stage.json"
}
```

### 1. Approve infrastructure provisioning and image build

The publisher prepares `approved.tfvars` with `account_id`, `approved_package_sha256`, `package_publisher_arn`, `controller_principal_arn`, and `create_isolated_network = true`. For a previously approved external network, use `create_isolated_network = false` and supply its unqualified `external_connector_arn`. The reviewer checks the ZIP hash against the independently reviewed package and the ARM64 public manifest, available managed base version, image/build-role permissions, network mode, and remaining headroom in the existing **$10 account-wide budget**. Protect the plan and keep the package key frozen against publisher changes through build completion.

```bash
python3 package.py "$APPROVED_ARM64_MANIFEST_DIGEST"
shasum -a 256 image.zip
terraform init
./microvm.sh provision-plan approved.tfvars
terraform show lifecycle-evidence/provision.tfplan
# Reviewer
issue_approval provision lifecycle-evidence/provision.tfplan
# Publisher
./microvm.sh provision-apply "$APPROVAL_DIR/provision.json"
```

**Acceptance.** The saved plan matches its approval and applies successfully. The wrapper records the release outputs only after success. This stage authorizes one infrastructure apply and image build. If an apply fails or is interrupted, preserve the attempt marker and reconcile state under human authority before recovery.

### 2. Approve one MicroVM launch

The publisher exports the built image and current S3 object metadata. Query the current key without `--version-id` because the image builder reads the unqualified URI. The launch review compares the returned object version and SHA-256 with Terraform, and checks the exact active, successful ARM64 image version, base and artifact URI. The publisher freeze and the independent identity of the exports remain human controls.

```bash
IMAGE_ARN=$(terraform output -raw image_arn)
IMAGE_VERSION=$(terraform output -raw image_version)
PACKAGE_PATH=$(terraform output -raw package_s3_uri)
PACKAGE_PATH=${PACKAGE_PATH#s3://}
aws --region eu-west-2 --output json lambda-microvms get-microvm-image-version \
  --image-identifier "$IMAGE_ARN" --image-version "$IMAGE_VERSION" \
  > lifecycle-evidence/image-version.json
aws --region eu-west-2 --output json s3api head-object \
  --bucket "${PACKAGE_PATH%%/*}" --key "${PACKAGE_PATH#*/}" --checksum-mode ENABLED \
  > lifecycle-evidence/package-head.json
aws --region eu-west-2 lambda-core list-network-connector-versions \
  --identifier "$(terraform output -raw launch_connector_arn)" --state ACTIVE \
  --query 'NetworkConnectorVersions[].VersionArn' --output text
# Set CONNECTOR_VERSION_ARN to the exact version selected for independent review.
aws --region eu-west-2 lambda-core get-network-connector --identifier "$CONNECTOR_VERSION_ARN"
```

The audit owner uses an existing trail outside the smoke stack. Set `TRAIL_ARN` to its ARN and `TRAIL_HOME_REGION` to its home region. Confirm it covers London, is logging to reviewer-controlled storage, and has a healthy delivery path. If it lacks this selector, the audit owner adds it only with approval for the trail change. `put-event-selectors` replaces the selector set, so preserve and compare the prior configuration. The following command prepares a merged set only for an existing trail with advanced selectors and no conflicting selector of the same name. If the trail uses basic selectors, stop and have the audit owner choose an approved advanced-selector trail or independently approve a migration. Retain the original advanced selector set outside the smoke stack for restoration.

```bash
aws --region "$TRAIL_HOME_REGION" --output json cloudtrail get-event-selectors \
  --trail-name "$TRAIL_ARN" > lifecycle-evidence/trail-before.json
jq -e --arg image "$IMAGE_ARN" '
  select((.AdvancedEventSelectors | type) == "array" and
         ((.EventSelectors // []) | length) == 0 and
         all(.AdvancedEventSelectors[]; .Name != "Northstar lifecycle smoke")) |
  .AdvancedEventSelectors + [{
    Name:"Northstar lifecycle smoke",
    FieldSelectors:[
      {Field:"eventCategory",Equals:["Data"]},
      {Field:"resources.type",Equals:["AWS::Lambda::MicrovmImage"]},
      {Field:"resources.ARN",Equals:[$image]},
      {Field:"eventName",Equals:["RunMicrovm","TerminateMicrovm"]}
    ]
  }]
' lifecycle-evidence/trail-before.json > lifecycle-evidence/trail-proposed.json
# Audit owner, after checking the selector diff and confirming the trail has not changed
aws --region "$TRAIL_HOME_REGION" cloudtrail put-event-selectors --trail-name "$TRAIL_ARN" \
  --advanced-event-selectors file://lifecycle-evidence/trail-proposed.json
```

If the exact selector already exists, skip the change. In either case the audit owner exports fresh readbacks. Use the same trail ARN in both calls.

```bash
aws --region "$TRAIL_HOME_REGION" --output json cloudtrail get-event-selectors \
  --trail-name "$TRAIL_ARN" > lifecycle-evidence/trail-selectors.json
aws --region "$TRAIL_HOME_REGION" --output json cloudtrail get-trail-status \
  --name "$TRAIL_ARN" > lifecycle-evidence/trail-status.json
```

**Acceptance before launch.** Reconcile the release outputs, image description and current S3 metadata. Confirm the connector is active and configured as approved. The security owner verifies effective same-account launch and connector-pass authorization, no runtime role passing, and exclusive access to the dedicated launcher role from this trusted controller. The IAM policy permits the image and the named connectors. Image version, required connector presence, request deadline and one-attempt behavior are controller checks. Direct credential use or another checkout bypasses those controller checks. If scoped connector authorization cannot be confirmed, stop and return to the security owner. Verify live trail delivery and installed AWS CLI behavior separately. The local gate checks the exported selector shape and logging status, and cannot independently prove their freshness or authenticity.

```bash
export NORTHSTAR_RUN_TOKEN="$APPROVED_RUN_TOKEN"
./microvm.sh launch-plan "$IMAGE_ARN" "$IMAGE_VERSION" "$CONNECTOR_VERSION_ARN"
jq . lifecycle-evidence/launch-review.json
# Reviewer, after matching the release, request, fresh audit exports and role/connector approvals
issue_approval launch lifecycle-evidence/launch-review.json
# Controller under the dedicated launcher role, using the same token and arguments
./microvm.sh run "$IMAGE_ARN" "$IMAGE_VERSION" "$CONNECTOR_VERSION_ARN" "$APPROVAL_DIR/launch.json"
./microvm.sh status
```

The wrapper rebuilds the launch review before sending the request and rejects changed inputs, output drift or a mismatched approval. A single-checkout lock and persistent journal permit one launch attempt, including an ambiguous failure. The CLI uses standard retries, three attempts total with one token. Confirm `RUNNING` for the returned ID. If a launch response is missing, stop and have the audit owner reconcile the exact request and any VM before a human-authorized recovery. Keep the request journal.

### 3. Approve evidence-backed teardown

The launcher identity polls with `./microvm.sh status` until the same VM returns `TERMINATED` with timestamps and reason. If it remains active after the approved deadline, record the smoke failure and use the authorised `drain` path immediately. Then capture terminal status. For normal completion, drain only after observing the terminal state. Drain disables further launches in the checkout and waits for empty active inventory.

```bash
./microvm.sh status
./microvm.sh drain
# Repeat status after drain if the VM was terminated by cleanup
./microvm.sh status
```

The independent audit owner exports the original CloudTrail log objects covering the run. Set `TRAIL_LOG_URI_1` and, if needed, `TRAIL_LOG_URI_2` to the identified gzip object URIs. The copy-and-merge example uses two log objects. For one object omit the second download and second input. Preserve the original log objects in the audit store. CloudTrail delivery may lag. Event History and `lookup-events` cover management events and cannot supply these data records.

```bash
aws s3 cp "$TRAIL_LOG_URI_1" lifecycle-evidence/trail-1.json.gz
aws s3 cp "$TRAIL_LOG_URI_2" lifecycle-evidence/trail-2.json.gz
gzip -dc lifecycle-evidence/trail-1.json.gz lifecycle-evidence/trail-2.json.gz |
  jq -s '{Records: map(.Records[]) }' > lifecycle-evidence/cloudtrail.json
# Approved teardown identity with necessary CloudWatch and lifecycle read access
./microvm.sh destroy-plan approved.tfvars
terraform show lifecycle-evidence/destroy.tfplan
jq . lifecycle-evidence/lifecycle-result.json
```

**Acceptance before destroy.** The code requires a fresh empty active inventory, matching terminal status and parseable timestamps, build logs, and a matching CloudTrail launch event for the caller, image version and VM ID. A drain-issued termination also requires its CloudTrail data event. It writes the manifest and binds it to the saved destroy plan. The reviewer checks that the independently preserved evidence reproduces the manifest before issuing the receipt. Treat `RUNNING` followed by service-driven `TERMINATED` within the approved lifecycle as the smoke acceptance criterion. An empty inventory, a manual drain, or missing proof of service-driven termination cannot establish that result. A failed smoke with terminal evidence can still be approved for cleanup. Keep the archive and approvals in reviewer-controlled storage outside this stack.

```bash
# Reviewer, after checking the independent archive and exact destroy plan
issue_approval destroy lifecycle-evidence/destroy-review.json
# Teardown operator
./microvm.sh destroy-apply "$APPROVAL_DIR/destroy.json"
terraform state list
```

Verify the AWS inventory using the IDs from the saved destroy plan. The following checks expect empty lists or an explicit AWS resource-not-found result. Treat access denied, timeouts and other errors as unverified.

```bash
aws --region eu-west-2 lambda-microvms list-microvms --image-identifier "$IMAGE_ARN"
aws --region eu-west-2 lambda-microvms get-microvm-image --image-identifier "$IMAGE_ARN"
aws --region eu-west-2 s3api head-bucket --bucket "${PACKAGE_PATH%%/*}"
aws --region eu-west-2 logs describe-log-groups \
  --log-group-name-prefix /aws/lambda-microvms/northstar-microvm-lifecycle
aws iam get-role --role-name northstar-microvm-lifecycle-build
aws iam get-role --role-name northstar-microvm-lifecycle-launcher
# Dedicated network only. Set SMOKE_VPC_ID to the VPC ID in the reviewed destroy plan.
aws --region eu-west-2 lambda-core get-network-connector --identifier "${CONNECTOR_VERSION_ARN%:*}"
aws --region eu-west-2 ec2 describe-network-interfaces --filters "Name=vpc-id,Values=$SMOKE_VPC_ID"
aws --region eu-west-2 ec2 describe-subnets --filters "Name=vpc-id,Values=$SMOKE_VPC_ID"
aws --region eu-west-2 ec2 describe-vpcs --filters "Name=vpc-id,Values=$SMOKE_VPC_ID"
aws iam get-role --role-name northstar-microvm-lifecycle-connector
```

Terraform checks empty state, which cannot prove there are no AWS orphans. The audit trail and its retained evidence survive. If the audit owner added the temporary selector, compare current selectors with the saved proposal and, only if they still match and restoration is approved, restore the saved set. Never overwrite concurrent audit changes.

```bash
aws --region "$TRAIL_HOME_REGION" --output json cloudtrail get-event-selectors \
  --trail-name "$TRAIL_ARN" > lifecycle-evidence/trail-after.json
jq -S '.AdvancedEventSelectors' lifecycle-evidence/trail-after.json > lifecycle-evidence/trail-actual-set.json
jq -S . lifecycle-evidence/trail-proposed.json > lifecycle-evidence/trail-expected-set.json
cmp lifecycle-evidence/trail-actual-set.json lifecycle-evidence/trail-expected-set.json &&
  jq '.AdvancedEventSelectors' lifecycle-evidence/trail-before.json > lifecycle-evidence/trail-restore.json &&
  aws --region "$TRAIL_HOME_REGION" cloudtrail put-event-selectors --trail-name "$TRAIL_ARN" \
    --advanced-event-selectors file://lifecycle-evidence/trail-restore.json
```

The wrappers enforce plan and evidence integrity for this path. Human-controlled AWS authority must prevent direct Terraform or API use from bypassing it. A partial build with no build logs, lost launch response, or unresolved evidence or teardown mismatch requires independent reconciliation and a separately approved recovery, with available records preserved first. Guest isolation verification and Codex credentials remain separate.

## London cost envelope

Verified public USD on-demand rates for `eu-west-2` on 4 December 2026. The AWS Lambda regional offer (`AWSLambda`, version `20261125205755`) lists ARM at **$0.0000388692/vCPU-second** and **$0.0000051462/GB-second**, snapshot reads at **$0.0021754270/GB**, writes at **$0.0055641113/GB** and storage at **$0.0001288889/GB-hour**. AWS bills at least 168 hours per image. A 2 GB / 1 vCPU baseline can burst to 8 GB / 4 vCPU. [London Lambda rate card](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AWSLambda/20261125205755/eu-west-2/index.json) · [Lambda billing rules](https://aws.amazon.com/lambda/pricing/)

| Component | One 30-minute smoke | 20 × 30 minutes in a 31-day month |
| --- | ---: | ---: |
| ARM execution at sustained 4× peak | $0.3540 | $7.0793 |
| Launch reads, assuming 2 GB read per start | $0.0044 | $0.0870 |
| Image storage, 2 GB each | $0.0433 for one image at the one-week minimum | $0.3836 for two images held 744 hours |
| Build allowance | $0.25 for one build | $0.50 for two builds |
| S3 and CloudWatch build logs combined | $0.09 | $0.09 |
| Incremental networking allocation | $0 under the assumptions below | $0 under the assumptions below |
| **Planning total** | **$0.74** | **$8.14** |

At baseline, compute alone is $0.0885 for one run or $1.7698 for 20. The $8.14 peak scenario would leave $1.86 only if the rest of the account had no spend. This stack uses the existing $10 account-wide budget and creates no additional budget or alert. The budget is an alert, so the trusted controller limits the approved test to one launch. CloudTrail delivery for an S3-backed trail costs $0.10 per 100,000 data events ($0.000001 each, or $0.000002 for one launch and one manual termination), plus audit storage, requests or queries. The exact-image selector limits incremental event volume. [AWS CloudTrail pricing](https://aws.amazon.com/cloudtrail/pricing/)

The monthly figure is a stress estimate within the stated launch count, image size and retention assumptions. Build billing has no separately identified MicroVM build SKU in the London Lambda offer. The reserve is provisional. For comparison, ten minutes metered at the configured ARM peak would cost about $0.118 per build before snapshot activity. Confirm metering and actual image size after the first approved bill. Suspension and resume are outside this plan, so the runtime estimate contains no suspend writes or resume reads.

The $0.09 allowance covers up to 0.1 GB-month of S3 Standard at $0.024/GB-month, 100 PUT/LIST and 100 GET requests, and 0.1 GB of Standard build log ingestion at $0.5985/GB plus up to 0.1 GB-month of log storage at $0.0315/GB-month. S3 request rates are $0.0053 per 1,000 PUT/LIST and $0.0042 per 10,000 GET. The estimate assumes no credits, no material guest data transfer, no new metered networking appliances, and no shared-network chargeback. The dedicated isolated network adds **$0 expected fixed cost**. AWS does not charge for the VPC itself, the design allocates no public IPs or metered network appliances, and the London Lambda public rate card has no separate connector hourly SKU. With no permitted workload traffic the expected incremental network transfer charge is **$0**. These figures are rate-card estimates pending billing verification. [AWS VPC billing](https://aws.amazon.com/vpc/faqs/) · [AWS Lambda transfer and connector networking](https://aws.amazon.com/lambda/pricing/) Connector VPC traffic, DNS Firewall usage, any shared allocation, taxes and future Codex usage can add cost. Route 53 DNS Firewall Foundational starts at $0.60 per million inspected queries plus applicable custom domain-list charges. Review shared-VPC query volume before applying a VPC-wide rule. [London S3 rate card](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonS3/20261129213300/eu-west-2/index.json) · [London CloudWatch rate card](https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonCloudWatch/20261125150240/eu-west-2/index.json) · [Route 53 pricing](https://aws.amazon.com/route53/pricing/)

## Offline regression checks

Use Terraform 1.17.3 as validated for the mocked suite. Generate the test ZIP with the all-zero public manifest digest below. It is a local fixture and must be replaced with the independently reviewed package before any deployment. Terraform needs the ZIP present even during validation because the configuration reads the package bytes.

```bash
cd infrastructure
python3 package.py "sha256:$(printf '%064d' 0)"
terraform fmt -recursive -check
terraform init -backend=false
terraform validate
terraform test
python3 -m unittest discover -s tests -v
bash -n microvm.sh
```

The mocked Terraform runs cover the dedicated and external network modes, explicit CPU and upload protections, and rejection of an unapproved hash or a cross-account connector. Stubbed controller checks cover request defaults, lock contention, active VM and connector rejection, retry configuration, an ambiguous launch consuming the allowance, approval binding, changed package and audit inputs, a required terminal record and manual termination event, and rejection of changed evidence at destroy apply. Cloud-side authorization, connector/DNS behavior, audit delivery and event fields, actual deadline behavior, and ENI cleanup remain unverified. Guest isolation and Codex executor credentials retain separate experiment scope.
