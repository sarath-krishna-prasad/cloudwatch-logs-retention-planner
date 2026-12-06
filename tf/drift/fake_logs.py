#!/usr/bin/env python3
"""A tiny stand-in for the CloudWatch Logs JSON API, just enough for Terraform's
aws_cloudwatch_log_group. This is NOT AWS.

It emulates one documented behaviour of DescribeLogGroups: when an account-level
retention policy applies to a log group, retentionInDays reports the policy's value and
retentionPolicyName is set. For NEVER_EXPIRE, retentionInDays is left out.

The policy is read from a JSON file on every request, so a script can change it between
Terraform runs: {"name": "...", "prefix": "...", "retentionInDays": 90 or "NEVER_EXPIRE"}.
Delete the file to remove the policy.

Usage: fake_logs.py <port> <policy-file> <calls-log>
"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

HANDLED_NO_OP = ("TagResource", "UntagResource", "PutDeletionProtection",
                 "PutBearerTokenAuthentication")


class Handler(BaseHTTPRequestHandler):
    state = {}
    policy_file = None
    calls = None

    def log_message(self, *args):
        pass

    def policy(self):
        if self.policy_file and os.path.exists(self.policy_file):
            with open(self.policy_file) as fh:
                return json.load(fh)
        return None

    def view(self, group):
        out = dict(group)
        p = self.policy()
        if p and group["logGroupName"].startswith(p.get("prefix", "")):
            out["retentionPolicyName"] = p["name"]
            if p["retentionInDays"] == "NEVER_EXPIRE":
                out.pop("retentionInDays", None)
            else:
                out["retentionInDays"] = p["retentionInDays"]
        return out

    def handle_op(self, op, body):
        state = self.state
        if op == "CreateLogGroup":
            n = body["logGroupName"]
            state[n] = {
                "logGroupName": n, "creationTime": int(time.time() * 1000),
                "arn": f"arn:aws:logs:us-east-1:111122223333:log-group:{n}:*",
                "logGroupArn": f"arn:aws:logs:us-east-1:111122223333:log-group:{n}",
                "storedBytes": 0, "metricFilterCount": 0,
                "logGroupClass": body.get("logGroupClass", "STANDARD"),
                "deletionProtectionEnabled": False}
        elif op == "PutRetentionPolicy":
            state[body["logGroupName"]]["retentionInDays"] = body["retentionInDays"]
        elif op == "DeleteRetentionPolicy":
            state[body["logGroupName"]].pop("retentionInDays", None)
        elif op == "DescribeLogGroups":
            prefix = body.get("logGroupNamePrefix", "")
            ids = body.get("logGroupIdentifiers")
            return {"logGroups": [
                self.view(g) for n, g in sorted(state.items())
                if n.startswith(prefix) and (not ids or n in ids or g["logGroupArn"] in ids)]}
        elif op in ("ListTagsForResource", "ListTagsLogGroup"):
            return {"tags": {}}
        elif op == "DeleteLogGroup":
            state.pop(body["logGroupName"], None)
        elif op not in HANDLED_NO_OP:
            self.calls.write(f"UNHANDLED {op}\n")
            self.calls.flush()
        return {}

    def do_POST(self):
        op = self.headers.get("X-Amz-Target", "").split(".")[-1]
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        self.calls.write(f"{op} {json.dumps(body)}\n")
        self.calls.flush()
        data = json.dumps(self.handle_op(op, body)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-amz-json-1.1")
        self.send_header("x-amzn-RequestId", "fake-req")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def serve(port, policy_file, calls_path):
    Handler.state = {}
    Handler.policy_file = policy_file
    Handler.calls = open(calls_path, "a")
    return HTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    serve(int(sys.argv[1]), sys.argv[2], sys.argv[3]).serve_forever()
