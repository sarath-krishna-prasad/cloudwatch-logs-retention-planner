#!/usr/bin/env bash
# Does the Terraform AWS provider accept policy_type = "RETENTION_POLICY"?
# Usage: validate.sh [provider-version]   (default 6.75.0)
# No AWS account and no API call: the credentials in main.tf are fake and validate is offline.
set -uo pipefail
version="${1:-6.75.0}"
here="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
sed "s/__AWS_PROVIDER_VERSION__/$version/" "$here/main.tf" > "$work/main.tf"
cd "$work" || exit 1
terraform init -backend=false -input=false -no-color > init.log 2>&1 || { cat init.log; exit 2; }
echo "provider hashicorp/aws $version"
echo "\$ terraform validate"
out=$(terraform validate -no-color 2>&1)
rc=$?
echo "$out"
echo "(exit $rc)"
exit $rc
