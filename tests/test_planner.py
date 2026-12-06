import json
import re
import subprocess
import sys
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

import retention_plan as rp

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples"
GOLDEN = ROOT / "tests" / "golden"
NOW = 1_800_000_000_000
DAY_MS = 86_400_000


def group(name, own=None, created=NOW - 100 * DAY_MS, stored=2**30):
    g = {"logGroupName": name, "creationTime": created, "storedBytes": stored}
    if own is not None:
        g["retentionInDays"] = own
    return g


def policy(name, days, prefix="", mode="RETROACTIVE", created=None):
    p = {"name": name, "prefix": prefix, "retentionInDays": days, "enforcementMode": mode}
    if created is not None:
        p["createdAtMs"] = created
    return p


def effective(result):
    return {r[0]: (r[2], r[3], r[4]) for r in result["rows"]}


def run_cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "retention_plan.py"), *map(str, args)],
                          capture_output=True, text=True, check=False)


# ---- the documented rules ----

def test_matching_policy_replaces_the_groups_own_retention_both_ways():
    groups = [group("/a/long", 731), group("/a/short", 7), group("/a/never")]
    res = plan = rp.plan(groups, [policy("p", 90, "/a/")], NOW)
    assert effective(plan) == {"/a/long": ("90d", "SHORTER", "p"),
                               "/a/short": ("90d", "longer", "p"),
                               "/a/never": ("90d", "SHORTER", "p")}
    assert [s[0] for s in res["shorter"]] == ["/a/long", "/a/never"]
    assert [s[0] for s in res["longer"]] == ["/a/short"]


def test_longest_matching_policy_wins_so_a_shorter_exception_never_applies():
    plan = rp.plan([group("/aws/lambda/x", 14)],
                   [policy("all-90", 90), policy("lambda-30", 30, "/aws/lambda")], NOW)
    assert effective(plan)["/aws/lambda/x"] == ("90d", "longer", "all-90")


def test_never_expire_counts_as_the_longest():
    plan = rp.plan([group("/s/x", 2557)],
                   [policy("a", 365, "/s"), policy("b", "NEVER_EXPIRE", "/s")], NOW)
    assert effective(plan)["/s/x"] == ("never", "longer", "b")


def test_group_with_no_matching_policy_keeps_its_own_setting():
    plan = rp.plan([group("/other", 14)], [policy("p", 90, "/a/")], NOW)
    assert effective(plan)["/other"] == ("14d", "same", "(log group setting)")


def test_prefix_is_a_plain_prefix_not_a_wildcard():
    plan = rp.plan([group("/aws/containerinsights/prod-shop/performance", 14)],
                   [policy("p", 90, "/aws/containerinsights/performance")], NOW)
    assert effective(plan)["/aws/containerinsights/prod-shop/performance"][1] == "same"


def test_new_only_skips_groups_that_existed_when_the_policy_was_created():
    created = NOW - 10 * DAY_MS
    old = group("/a/old", 14, created=created - DAY_MS)
    new = group("/a/new", 14, created=created + DAY_MS)
    plan = rp.plan([old, new], [policy("p", 90, "/a/", "NEW_ONLY", created)], NOW)
    assert effective(plan)["/a/old"] == ("14d", "same", "(log group setting)")
    assert effective(plan)["/a/new"] == ("90d", "longer", "p")


def test_new_only_without_a_creation_time_means_the_policy_is_created_now():
    old = group("/a/old", 14, created=NOW - DAY_MS)
    plan = rp.plan([old], [policy("p", 90, "/a/", "NEW_ONLY")], NOW)
    assert effective(plan)["/a/old"][1] == "same"


def test_retroactive_beats_a_longer_new_only_only_on_existing_groups():
    created = NOW - DAY_MS
    old = group("/a/old", 14, created=created - DAY_MS)
    plan = rp.plan([old], [policy("r", 90, "/a/"),
                           policy("n", 365, "/a/", "NEW_ONLY", created)], NOW)
    assert effective(plan)["/a/old"] == ("90d", "longer", "r")


# ---- warnings ----

def test_warns_about_a_policy_that_can_never_win():
    plan = rp.plan([group("/aws/lambda/x", 14)],
                   [policy("all-90", 90), policy("lambda-30", 30, "/aws/lambda")], NOW)
    assert any(w.startswith("lambda-30 (30d) can never win: all-90") for w in plan["warnings"])


def test_no_dead_policy_warning_when_the_broader_policy_is_shorter():
    plan = rp.plan([group("/security/x", 30)],
                   [policy("all-90", 90), policy("sec-1y", 365, "/security")], NOW)
    assert plan["warnings"] == []


def test_no_dead_policy_warning_when_the_longer_one_is_new_only():
    plan = rp.plan([group("/a/x", 30)], [policy("a", 365, "", "NEW_ONLY"), policy("b", 90, "/a")],
                   NOW)
    assert plan["warnings"] == []


def test_warns_about_a_value_outside_the_fixed_set():
    plan = rp.plan([group("/a/x")], [policy("two-weeks", 14, "/a")], NOW)
    assert "two-weeks: 14 is not an allowed value (min 30, fixed set)" in plan["warnings"]


def test_warns_past_twenty_policies():
    policies = [policy(f"p{i}", 90, f"/p{i}") for i in range(21)]
    assert "21 policies, the limit is 20 per Region" in rp.plan([group("/p1/x")], policies,
                                                                  NOW)["warnings"]


def test_warns_when_a_group_already_reports_an_account_policy():
    g = group("/a/x", 90)
    g["retentionPolicyName"] = "existing"
    [w] = rp.plan([g], [policy("p", 365, "/a")], NOW)["warnings"]
    assert "already reports account policy 'existing'" in w


# ---- input checks ----

@pytest.mark.parametrize("bad", [
    {"name": "x", "retentionInDays": 90},
    {"retentionInDays": 90, "enforcementMode": "RETROACTIVE"},
    {"name": "x", "retentionInDays": 90, "enforcementMode": "SOMETIMES"},
    {"name": "x", "retentionInDays": "ninety", "enforcementMode": "RETROACTIVE"},
])
def test_bad_policies_raise(bad):
    with pytest.raises(rp.PlanError):
        rp.plan([group("/a")], [bad], NOW)


def test_botocore_documents_the_same_valid_retention_values():
    c = boto3.client("logs", region_name="us-east-1", aws_access_key_id="x",
                     aws_secret_access_key="x")
    members = c.meta.service_model.operation_model("PutAccountPolicy").input_shape.members
    doc = re.sub("<[^>]+>", "", members["policyDocument"].documentation)
    m = re.search(r"Valid values are ([\d, and]+)\.", doc.split("Retention policy", 1)[-1])
    if not m:
        pytest.skip("botocore does not document the values in a form I can parse")
    documented = {int(x) for x in re.findall(r"\d+", m.group(1))}
    assert documented == rp.VALID


# ---- the sample data and the command line ----

@pytest.mark.parametrize("policies", ["naive", "scoped"])
def test_cli_output_matches_the_golden_file(policies):
    r = run_cli(SAMPLES / "log-groups.json", SAMPLES / f"policies-{policies}.json")
    assert r.stdout == (GOLDEN / f"{policies}.txt").read_text()
    assert r.returncode == 1


def test_naive_baseline_cuts_prod_audit_logs_and_stretches_dev_logs():
    groups = rp.load(SAMPLES / "log-groups.json", "logGroups")
    plan = rp.plan(groups, rp.load(SAMPLES / "policies-naive.json"), NOW)
    eff = effective(plan)
    assert eff["/aws/eks/prod-shop/cluster"] == ("90d", "SHORTER", "account-baseline-90d")
    assert eff["/aws/eks/prod-payments/cluster"][1] == "SHORTER"
    assert eff["/security/cloudtrail-org"] == ("365d", "SHORTER", "security-1y")
    assert eff["/aws/containerinsights/dev-shop/application"] == ("90d", "longer",
                                                                  "account-baseline-90d")
    assert len(plan["shorter"]) == 5 and len(plan["longer"]) == 4


def test_scoped_policies_only_cut_the_one_dev_group():
    groups = rp.load(SAMPLES / "log-groups.json", "logGroups")
    plan = rp.plan(groups, rp.load(SAMPLES / "policies-scoped.json"))
    assert [s[0] for s in plan["shorter"]] == ["/aws/eks/dev-shop/cluster"]


def test_cli_exits_zero_when_nothing_gets_shorter(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps([policy("up", 731, "/aws/eks/prod-")]))
    r = run_cli(SAMPLES / "log-groups.json", p)
    assert r.returncode == 0 and "SHORTER retention: 0" in r.stdout


def test_cli_json_output_has_the_same_findings():
    r = run_cli(SAMPLES / "log-groups.json", SAMPLES / "policies-scoped.json", "--json")
    data = json.loads(r.stdout)
    assert [s[0] for s in data["shorter"]] == ["/aws/eks/dev-shop/cluster"]
    assert len(data["rows"]) == 9


@pytest.mark.parametrize("case", ["missing", "not-json", "wrong-shape", "bad-policy"])
def test_cli_input_errors_exit_two(tmp_path, case):
    bad = tmp_path / "bad.json"
    files = {"missing": (tmp_path / "nope.json", SAMPLES / "policies-naive.json"),
             "not-json": (bad, SAMPLES / "policies-naive.json"),
             "wrong-shape": (SAMPLES / "policies-naive.json", SAMPLES / "policies-naive.json"),
             "bad-policy": (SAMPLES / "log-groups.json", bad)}[case]
    bad.write_text("{" if case == "not-json" else json.dumps([{"name": "x"}]))
    r = run_cli(*files)
    assert r.returncode == 2 and r.stderr.startswith("error:")


# ---- the real dry run ----

def test_dry_run_commands_match_the_article():
    cmds = rp.dry_run_commands(rp.load(SAMPLES / "policies-scoped.json"))
    assert cmds[0] == (
        "aws logs put-account-policy \\\n"
        "  --policy-name eks-prod-cp-2y \\\n"
        "  --policy-type RETENTION_POLICY \\\n"
        """  --policy-document '{"retentionInDays": 731, "enforcementMode": "RETROACTIVE"}' \\\n"""
        """  --selection-criteria 'LogGroupNamePrefix="/aws/eks/prod-"' \\\n"""
        "  --dry-run")


def test_all_account_policy_has_no_selection_criteria():
    [cmd] = rp.dry_run_commands([policy("all", 90)])
    assert "--selection-criteria" not in cmd


def test_cli_prints_the_dry_run_commands():
    r = run_cli(SAMPLES / "log-groups.json", SAMPLES / "policies-naive.json",
                "--dry-run-commands")
    assert r.returncode == 0
    assert r.stdout.count("aws logs put-account-policy") == 4 and "--dry-run" in r.stdout


@pytest.mark.parametrize("name", ["naive", "scoped"])
def test_every_planned_request_is_valid_for_the_real_api_model(name):
    """botocore's Stubber validates each request against the service model, so a wrong
    parameter or type in what the commands carry fails here. Nothing leaves the process."""
    c = boto3.client("logs", region_name="us-east-1", aws_access_key_id="dummy",
                     aws_secret_access_key="dummy")
    for p in rp.load(SAMPLES / f"policies-{name}.json"):
        req = rp.put_account_policy_request(p)
        with Stubber(c) as s:
            s.add_response("put_account_policy", {"dryRunResult": {"totalMatchedLogGroups": 0}},
                           req)
            assert c.put_account_policy(**req)["dryRunResult"] == {"totalMatchedLogGroups": 0}
            s.assert_no_pending_responses()


def test_a_wrong_dry_run_type_is_rejected_by_the_model():
    c = boto3.client("logs", region_name="us-east-1", aws_access_key_id="dummy",
                     aws_secret_access_key="dummy")
    with pytest.raises(Exception, match="dryRun"):
        c.put_account_policy(policyName="x", policyType="RETENTION_POLICY",
                             policyDocument="{}", dryRun="yes")
