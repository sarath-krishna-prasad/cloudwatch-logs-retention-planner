"""The Terraform labs, run for real. They need `terraform` and network access to the
provider registry, and take about a minute, so they skip when terraform is missing or
SKIP_TERRAFORM_TESTS is set."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(
    shutil.which("terraform") is None or os.environ.get("SKIP_TERRAFORM_TESTS"),
    reason="terraform not installed, or SKIP_TERRAFORM_TESTS set")


def run(script):
    return subprocess.run(["bash", str(ROOT / script)], capture_output=True, text=True,
                          check=False)


def test_provider_still_rejects_retention_policy():
    r = run("tf/validate/validate.sh")
    assert r.returncode == 1, r.stdout + r.stderr
    assert "expected policy_type to be one of" in r.stdout
    assert "got RETENTION_POLICY" in r.stdout


def sections(out):
    parts = {}
    for chunk in out.split("### ")[1:]:
        title, _, body = chunk.partition("\n")
        parts[title] = body
    return parts


def test_log_group_resources_drift_under_an_account_policy():
    r = run("tf/drift/run.sh")
    assert r.returncode == 0, r.stdout + r.stderr
    s = sections(r.stdout)
    titles = list(s)
    clean = s[titles[0]]
    assert "plan exit code 0" in clean

    base = s[titles[1]]
    assert "retention_in_days           = 90 -> 7" in base
    assert "retention_in_days           = 90 -> 365" in base
    assert "Plan: 0 to add, 2 to change, 0 to destroy." in base and "plan exit code 2" in base

    again = s[titles[2]]            # apply, then plan again: the same diff comes back
    assert "Apply complete! Resources: 0 added, 2 changed" in again
    assert "90 -> 7" in again and "90 -> 365" in again and "plan exit code 2" in again

    never = s[titles[3]]
    assert "retention_in_days           = 0 -> 365" in never
    assert "Plan: 0 to add, 1 to change, 0 to destroy." in never

    omit = s[titles[4]]             # omitting the argument does not help
    assert "retention_in_days           = 90 -> 0" in omit and "plan exit code 2" in omit

    ignored = s[titles[5]]          # ignore_changes does
    assert "No changes." in ignored and "plan exit code 0" in ignored
    assert "stand-in saw an operation it does not handle" not in r.stdout
