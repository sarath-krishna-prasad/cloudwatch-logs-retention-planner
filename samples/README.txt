Made-up sample data for testing retention_plan.py. No real account, no real log groups.
Names and sizes are fabricated: two prod EKS clusters, a dev cluster, Container Insights,
two Lambdas and a CloudTrail group.

log-groups.json      shaped like `aws logs describe-log-groups` output
policies-naive.json  the policy set most people write first: 90 day baseline for the whole
                     account, 1 year for /security, plus "shorter" policies for Lambda and dev
policies-scoped.json the same account with prefix-scoped policies that only go up, plus one
                     deliberate cut and one NEW_ONLY policy
