# cloudwatch-logs-retention-planner

An offline what-if for CloudWatch Logs account-level retention policies, plus two small Terraform labs that show where the provider stands today.

On November 9, 2026 CloudWatch Logs added account-level retention policies. The announcement makes a 90-day account baseline sound like a default that fills the gaps. It is not a default. It is an override, and it cuts both ways. This repo is how I worked out what that does to an EKS account before anyone pastes the announcement's example into a real one.

## The problem

Three rules from the CloudWatch Logs documentation and the `PutAccountPolicy` API reference change the mental model:

1. **A matching account policy replaces the log group's own retention.** Shorter or longer, it does not matter. A group set to keep 10 years, hit by a 90-day policy, loses everything older than 90 days.
2. **When several account policies match, the longest wins.** `NEVER_EXPIRE` counts as the longest.
3. **The minimum is 30 days**, from a fixed list of values.

Add that selection is by log group name prefix only, there are 20 retention policies per Region, and a new policy takes effect 24 hours later. Put rules 1 and 2 together and you cannot carve out a shorter exception: if an all-account policy says 90 days, a separate `/aws/lambda` policy at 30 days never wins.

## What I found

I ran a what-if over a made-up account (`samples/`): two prod EKS clusters with control plane logging, a dev cluster, Container Insights, two Lambdas and a CloudTrail group. First with the policy set most people write first, a 90-day baseline, 1 year for `/security`, and "shorter" policies for Lambda and dev:

- The prod control plane groups, which hold the Kubernetes audit stream if you enabled it, drop from one and two years to 90 days. The CloudTrail group drops from seven years to one.
- The high-volume, low-value groups go the other way. Container Insights `performance` and the dev application logs were short on purpose. Now they keep three to thirteen times as much data, and storage is billed on it.
- The "shorter" Lambda and dev policies can never win, and the 14-day one is not an allowed value.

Because exceptions can only be longer, the safe shape is backwards from the announcement: skip the all-account baseline, scope by prefix and go up from there, and use `NEW_ONLY` where you only want to fix the future. For EKS the names decide whether that is even possible. The cluster name sits in the middle of `/aws/containerinsights/<cluster>/performance`, and prefixes cannot skip over it. If your clusters are named `prod-*` and `dev-*`, one prefix covers each environment. If they are named after products, you write a policy per cluster and the 20-policy limit arrives quickly.

**Terraform.** On November 10 `terraform validate` against hashicorp/aws 6.72.0 rejected `policy_type = "RETENTION_POLICY"`. I re-ran it on December 7 against 6.75.0 and got the same error. The upstream request, hashicorp/terraform-provider-aws#50870, was still open when I looked. The AWS SDK model in botocore already lists `RETENTION_POLICY`, so this is the provider, not the API.

**Drift.** The API reference says that when an account policy applies, `DescribeLogGroups` reports the policy's `retentionInDays` and adds `retentionPolicyName`, and that for `NEVER_EXPIRE` it leaves `retentionInDays` out. Terraform reads that field. I pointed the provider at a local stand-in that returns exactly that, and got drift on existing `aws_cloudwatch_log_group` resources. Apply, plan again, same diff. Omitting `retention_in_days` did not help. `lifecycle { ignore_changes = [retention_in_days] }` did. All of this is from the stand-in, not from AWS (see the limitations).

## How to run

Python 3.10 or newer, standard library only for the planner.

```bash
./retention_plan.py samples/log-groups.json samples/policies-naive.json
./retention_plan.py samples/log-groups.json samples/policies-scoped.json
```

For your own account, export the groups and write your planned policies in the same format as `samples/policies-*.json` (`name`, `prefix`, `retentionInDays`, `enforcementMode`, and `createdAtMs` for `NEW_ONLY`):

```bash
aws logs describe-log-groups > log-groups.json
./retention_plan.py log-groups.json policies.json
```

Then run the real dry run for each policy. The planner prints the commands:

```bash
./retention_plan.py log-groups.json policies.json --dry-run-commands
```

`dryRunResult` counts the groups whose retention gets longer, shorter or stays the same, and `topLogGroupsImpacted` lists up to 20 groups sorted by stored bytes. That list is the biggest groups, not the ones losing data. `decreasedRetentionLogGroupCount` is the number to stop on.

Options: `--json` prints the result as JSON. Exit code is 0 when no group gets shorter retention, 1 when at least one does, and 2 for bad input, so it can sit in a review step.

### Terraform labs

They need Terraform and network access to the provider registry, and use no AWS account. The credentials in the files are fake.

```bash
tf/validate/validate.sh            # does the provider accept RETENTION_POLICY? (default 6.75.0)
tf/drift/run.sh                    # drift against the Logs API stand-in
tf/drift/run.sh 6.72.0             # or pin another provider version
```

## Sample output

The naive policy set against the sample account (`samples/policies-naive.json`):

```
log group                                        own     eff  change       GiB  winner
/aws/eks/prod-shop/cluster                      365d     90d  SHORTER    410.0  account-baseline-90d
/aws/eks/prod-payments/cluster                  731d     90d  SHORTER    260.0  account-baseline-90d
/aws/eks/dev-shop/cluster                      never     90d  SHORTER     95.0  account-baseline-90d
/aws/containerinsights/prod-shop/application     30d     90d  longer     820.0  account-baseline-90d
/aws/containerinsights/prod-shop/performance     14d     90d  longer     300.0  account-baseline-90d
/aws/containerinsights/dev-shop/application       7d     90d  longer     120.0  account-baseline-90d
/aws/lambda/thumbnailer                          14d     90d  longer      12.0  account-baseline-90d
/aws/lambda/legacy-cron                        never     90d  SHORTER     40.0  account-baseline-90d
/security/cloudtrail-org                       2557d    365d  SHORTER    900.0  security-1y

matched groups getting SHORTER retention: 5 (history older than the new value will be deleted)
  (the per-group list is trimmed here)
warnings:
  ! dev-14d: 14 is not an allowed value (min 30, fixed set)
  ! lambda-30d (30d) can never win: account-baseline-90d covers the same groups with 90d
  ! dev-14d (14d) can never win: account-baseline-90d covers the same groups with 90d
```

The scoped set (`samples/policies-scoped.json`) changes one thing on purpose, a dev control plane group that never expired, and makes the rest longer or leaves it alone:

```
/aws/eks/prod-shop/cluster                      365d    731d  longer     410.0  eks-prod-cp-2y
/aws/eks/dev-shop/cluster                      never     30d  SHORTER     95.0  eks-dev-cp-30d
/aws/containerinsights/prod-shop/performance     14d     14d  same       300.0  (log group setting)
/security/cloudtrail-org                       2557d   never  longer     900.0  security-never
```

The Terraform drift lab, from `evidence/2026-12-07-drift-provider-6.75.0.txt`:

```
### emulate an all-account 90 day policy
      ~ retention_in_days           = 90 -> 7
      ~ retention_in_days           = 90 -> 365
Plan: 0 to add, 2 to change, 0 to destroy.

### emulate a NEVER_EXPIRE policy on /aws/eks/
      ~ retention_in_days           = 0 -> 365

### ignore_changes = [retention_in_days] on both groups
No changes. Your infrastructure matches the configuration.
```

## Tests

```bash
python -m pip install -r requirements-dev.txt
ruff check .
python -m pytest -q                      # add SKIP_TERRAFORM_TESTS=1 if you have no Terraform
```

There are 42 tests. 40 run in about two seconds and 2 run the Terraform labs for about a minute. They cover each documented rule, `NEW_ONLY` handling, every warning, bad input, the golden output for both sample policy sets, the stand-in Logs endpoint, and the two Terraform labs. Every request the planner builds for the real dry run is validated against botocore's `PutAccountPolicy` model, and the planner's allowed retention values are compared with the ones botocore documents. I ran them on Python 3.10 and 3.13.

## Limitations

- The planner applies the rules as AWS documents them. I have not run any of this against a live account, so run the real `--dry-run` before you trust it with audit logs.
- The Terraform drift result comes from a local stand-in that emulates one documented behavior of `DescribeLogGroups`. Whether the real `PutRetentionPolicy` call succeeds quietly or fails under an account policy is not documented, and I have not checked. Either way, the noise would start about 24 hours after the policy is created.
- The provider results are a snapshot: 6.72.0 on November 10 and 6.75.0 on December 7. A later release may accept `RETENTION_POLICY`.
- If an account policy already applies, `describe-log-groups` reports the policy's value as the group's retention, so the "own" column would be wrong. The planner warns when it sees `retentionPolicyName` in the input.
- It does not model the 24-hour delay, the lag after a policy is deleted, log group classes, or Regions. Policies are per Region, so run it once for each.
- `storedBytes` is only as current as the export.
- This is a planning aid. It does not check permissions. Creating a policy needs `logs:PutAccountPolicy` plus `logs:PutRetentionPolicy`, and anyone holding both can shorten retention on every audit log group in the account.

## Sources

- [AWS What's New: CloudWatch Logs account-level retention policies (Nov 9, 2026)](https://aws.amazon.com/about-aws/whats-new/2026/11/amazon-cloudwatch-log-retention/)
- [CloudWatch Logs User Guide: Working with log groups and log streams](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html)
- [CloudWatch Logs API Reference: PutAccountPolicy](https://docs.aws.amazon.com/AmazonCloudWatchLogs/latest/APIReference/API_PutAccountPolicy.html), DeleteAccountPolicy and DescribeLogGroups
- [Amazon EKS User Guide: Send control plane logs to CloudWatch Logs](https://docs.aws.amazon.com/eks/latest/userguide/control-plane-logs.html)
- [AWS Prescriptive Guidance: Logging for Amazon EKS](https://docs.aws.amazon.com/prescriptive-guidance/latest/implementing-logging-monitoring-cloudwatch/logging-for-amazon-eks.html)
- [terraform-provider-aws issue #50870](https://github.com/hashicorp/terraform-provider-aws/issues/50870)
- [terraform-aws-eks variables.tf](https://github.com/terraform-aws-modules/terraform-aws-eks/blob/master/variables.tf) (`cloudwatch_log_group_retention_in_days`, default 90)

## License

MIT. See `LICENSE`.
