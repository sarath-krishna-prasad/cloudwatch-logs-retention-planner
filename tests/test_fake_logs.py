"""The Logs API stand-in used by the Terraform drift lab."""
import json
import threading
import urllib.request

import fake_logs
import pytest


@pytest.fixture
def server(tmp_path):
    policy = tmp_path / "policy.json"
    srv = fake_logs.serve(0, str(policy), str(tmp_path / "calls.log"))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv.server_address[1], policy, tmp_path / "calls.log"
    srv.shutdown()
    srv.server_close()
    fake_logs.Handler.calls.close()


def call(port, op, body):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/", data=json.dumps(body).encode(), method="POST",
        headers={"X-Amz-Target": f"Logs_20140328.{op}",
                 "Content-Type": "application/x-amz-json-1.1"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read())


def make(port, name, days):
    call(port, "CreateLogGroup", {"logGroupName": name})
    call(port, "PutRetentionPolicy", {"logGroupName": name, "retentionInDays": days})


def describe(port, name):
    return call(port, "DescribeLogGroups", {"logGroupNamePrefix": name})["logGroups"][0]


def test_without_a_policy_the_groups_own_retention_is_reported(server):
    port, _, _ = server
    make(port, "/aws/eks/prod-shop/cluster", 365)
    g = describe(port, "/aws/eks/prod-shop/cluster")
    assert g["retentionInDays"] == 365 and "retentionPolicyName" not in g


def test_a_matching_policy_overrides_the_reported_value_and_names_itself(server):
    port, policy, _ = server
    make(port, "/aws/eks/prod-shop/cluster", 365)
    make(port, "/other/group", 7)
    policy.write_text(json.dumps({"name": "base", "prefix": "/aws/eks/", "retentionInDays": 90}))
    g = describe(port, "/aws/eks/prod-shop/cluster")
    assert g["retentionInDays"] == 90 and g["retentionPolicyName"] == "base"
    assert describe(port, "/other/group")["retentionInDays"] == 7


def test_never_expire_policy_omits_retention_in_days(server):
    port, policy, _ = server
    make(port, "/aws/eks/prod-shop/cluster", 365)
    policy.write_text(json.dumps({"name": "n", "prefix": "", "retentionInDays": "NEVER_EXPIRE"}))
    g = describe(port, "/aws/eks/prod-shop/cluster")
    assert "retentionInDays" not in g and g["retentionPolicyName"] == "n"


def test_removing_the_policy_file_removes_the_override(server):
    port, policy, _ = server
    make(port, "/a", 30)
    policy.write_text(json.dumps({"name": "n", "prefix": "", "retentionInDays": 90}))
    assert describe(port, "/a")["retentionInDays"] == 90
    policy.unlink()
    assert describe(port, "/a")["retentionInDays"] == 30


def test_delete_and_unknown_operations(server):
    port, _, calls = server
    make(port, "/a", 30)
    call(port, "DeleteLogGroup", {"logGroupName": "/a"})
    assert call(port, "DescribeLogGroups", {})["logGroups"] == []
    call(port, "SomethingNew", {})
    assert "UNHANDLED SomethingNew" in calls.read_text()
