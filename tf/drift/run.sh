#!/usr/bin/env bash
# Terraform drift on aws_cloudwatch_log_group when an account-level retention policy applies,
# against a local stand-in for the Logs API (fake_logs.py). No AWS account, no AWS call.
# Usage: run.sh [provider-version]   (default 6.75.0)
#
# The stand-in only emulates the DescribeLogGroups behaviour the AWS API reference describes.
# What real AWS does has not been checked here.
set -uo pipefail
version="${1:-6.75.0}"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
policy="$work/account_policy.json"
port="$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')"

python3 "$here/fake_logs.py" "$port" "$policy" "$work/calls.log" &
server=$!
trap 'kill $server 2>/dev/null; rm -rf "$work"' EXIT
sleep 1

render() { sed -e "s/__AWS_PROVIDER_VERSION__/$version/" -e "s/__PORT__/$port/" "$1" > "$work/main.tf"; }
tf() { (cd "$work" && terraform "$@" -no-color -input=false 2>&1); }
step() { echo; echo "### $*"; }
show() { # print the plan lines that matter, then the exit code
  local out rc
  out="$(cd "$work" && terraform plan -detailed-exitcode -no-color -input=false 2>&1)"; rc=$?
  echo "$out" | grep -E "retention_in_days|^Plan:|No changes" || true
  echo "(plan exit code $rc: 0 clean, 2 changes)"
}

render "$here/main.tf"
tf init > "$work/init.log" || { cat "$work/init.log"; exit 2; }
echo "provider hashicorp/aws $version, Logs API stand-in on 127.0.0.1:$port"

step "create log groups at 7 and 365 days, no account policy"
tf apply -auto-approve | grep -E "^Apply complete"
show

step "emulate an all-account 90 day policy"
echo '{"name":"account-baseline-90d","prefix":"","retentionInDays":90}' > "$policy"
show
step "apply that plan, then plan again"
tf apply -auto-approve | grep -E "^Apply complete"
show

step "emulate a NEVER_EXPIRE policy on /aws/eks/"
echo '{"name":"eks-never","prefix":"/aws/eks/","retentionInDays":"NEVER_EXPIRE"}' > "$policy"
show

step "all-account 90 day policy again, retention_in_days left out on dev_app, ignore_changes on prod_cp"
echo '{"name":"account-baseline-90d","prefix":"","retentionInDays":90}' > "$policy"
render "$here/variants/omit.tf"
show

step "ignore_changes = [retention_in_days] on both groups"
render "$here/variants/ignore-all.tf"
show

if grep -q UNHANDLED "$work/calls.log"; then
  echo; echo "stand-in saw an operation it does not handle:"; grep UNHANDLED "$work/calls.log"
fi
