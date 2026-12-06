#!/usr/bin/env python3
"""Offline what-if for CloudWatch Logs account-level retention policies.

Feed it `aws logs describe-log-groups` output and a list of planned RETENTION_POLICY
documents. It applies the documented rules:

  * selection is by log group name prefix only, and no prefix means every log group
  * RETROACTIVE hits existing groups, NEW_ONLY only groups created after the policy
  * when several policies match, the longest wins, and NEVER_EXPIRE is the longest
  * a matching policy REPLACES the group's own retention, longer or shorter
  * the minimum is 30 days, from a fixed set of values, and 20 policies per Region

It is a planning aid, not a replacement for `--dry-run` against the real API. It makes no
API calls. `--dry-run-commands` prints the real dry run for each policy so you can do both.

    ./retention_plan.py log-groups.json policies.json

Exit code: 0 no group gets shorter retention, 1 at least one does, 2 unreadable input.
"""
import argparse
import json
import sys
import time

# Valid retentionInDays values, from the PutAccountPolicy documentation.
VALID = {30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922,
         3288, 3653}
MODES = ("RETROACTIVE", "NEW_ONLY")
MAX_POLICIES = 20
NEVER = 10**9


class PlanError(ValueError):
    """The input files are not usable."""


def days(v):
    if v in (None, "NEVER_EXPIRE"):
        return NEVER
    try:
        return int(v)
    except (TypeError, ValueError):
        raise PlanError(f"retentionInDays must be a number or NEVER_EXPIRE, got {v!r}") from None


def fmt(d):
    return "never" if d == NEVER else f"{d}d"


def gib(b):
    return f"{b / 2**30:7.1f}"


def check_policies(policies):
    for i, p in enumerate(policies):
        for key in ("name", "retentionInDays", "enforcementMode"):
            if key not in p:
                raise PlanError(f"policy #{i + 1} has no '{key}'")
        if p["enforcementMode"] not in MODES:
            raise PlanError(f"policy {p['name']}: enforcementMode must be one of {MODES}")
        days(p["retentionInDays"])


def plan(groups, policies, now_ms=None):
    """Return {"rows", "shorter", "longer", "warnings"} for the given groups and policies.

    A policy's optional createdAtMs only matters for NEW_ONLY. It defaults to now_ms.
    """
    check_policies(policies)
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    warnings = []
    if len(policies) > MAX_POLICIES:
        warnings.append(f"{len(policies)} policies, the limit is {MAX_POLICIES} per Region")
    for p in policies:
        r = p["retentionInDays"]
        if r != "NEVER_EXPIRE" and r not in VALID:
            warnings.append(f"{p['name']}: {r} is not an allowed value (min 30, fixed set)")
    # A retroactive policy whose prefix covers another policy's prefix and is longer
    # means the other policy is never the longest match for any group it covers.
    for p in policies:
        for q in policies:
            if q is p or not p.get("prefix", "").startswith(q.get("prefix", "")):
                continue
            if days(q["retentionInDays"]) > days(p["retentionInDays"]) \
                    and q["enforcementMode"] == "RETROACTIVE":
                warnings.append(
                    f"{p['name']} ({fmt(days(p['retentionInDays']))}) can never win: "
                    f"{q['name']} covers the same groups with {fmt(days(q['retentionInDays']))}")
                break
    for g in groups:
        if g.get("retentionPolicyName"):
            warnings.append(
                f"{g['logGroupName']} already reports account policy "
                f"'{g['retentionPolicyName']}', so its retention below is that policy's value, "
                f"not the group's own setting")

    rows, shorter, longer = [], [], []
    for g in groups:
        name, own = g["logGroupName"], days(g.get("retentionInDays"))
        stored = g.get("storedBytes", 0)
        match = []
        for p in policies:
            if not name.startswith(p.get("prefix", "")):
                continue
            if p["enforcementMode"] == "NEW_ONLY" \
                    and g["creationTime"] < p.get("createdAtMs", now_ms):
                continue
            match.append(p)
        if match:
            win = max(match, key=lambda p: days(p["retentionInDays"]))
            eff, by = days(win["retentionInDays"]), win["name"]
        else:
            eff, by = own, "(log group setting)"
        tag = "same"
        if eff < own:
            tag = "SHORTER"
            shorter.append((name, own, eff, stored))
        elif eff > own:
            tag = "longer"
            longer.append((name, own, eff, stored))
        rows.append((name, fmt(own), fmt(eff), tag, by, stored))
    return {"rows": rows, "shorter": shorter, "longer": longer, "warnings": warnings}


def render(result):
    rows = result["rows"]
    lines = []
    if rows:
        w = max(len(r[0]) for r in rows)
        head = f"{'log group':<{w}}  {'own':>6}  {'eff':>6}  {'change':<7}  {'GiB':>7}  winner"
        lines.append(head)
        for r in rows:
            lines.append(f"{r[0]:<{w}}  {r[1]:>6}  {r[2]:>6}  {r[3]:<7}  {gib(r[5])}  {r[4]}")
    lines.append("")
    lines.append(f"matched groups getting SHORTER retention: {len(result['shorter'])} "
                 "(history older than the new value will be deleted)")
    for n, o, e, b in result["shorter"]:
        lines.append(f"  - {n}: {fmt(o)} -> {fmt(e)}, {gib(b).strip()} GiB stored")
    lines.append(f"matched groups getting LONGER retention:  {len(result['longer'])} "
                 "(storage you were not paying for before)")
    for n, o, e, b in result["longer"]:
        lines.append(f"  - {n}: {fmt(o)} -> {fmt(e)}")
    if result["warnings"]:
        lines.append("")
        lines.append("warnings:")
        lines.extend("  ! " + x for x in result["warnings"])
    return "\n".join(lines)


def put_account_policy_request(p, dry_run=True):
    """The PutAccountPolicy request for one planned policy, as boto3 keyword arguments."""
    req = {
        "policyName": p["name"],
        "policyType": "RETENTION_POLICY",
        "policyDocument": json.dumps({"retentionInDays": p["retentionInDays"],
                                      "enforcementMode": p["enforcementMode"]}),
        "dryRun": dry_run,
    }
    if p.get("prefix"):
        req["selectionCriteria"] = f'LogGroupNamePrefix="{p["prefix"]}"'
    return req


def dry_run_commands(policies):
    """The real `aws logs put-account-policy --dry-run` for each policy, as shell lines."""
    check_policies(policies)
    out = []
    for p in policies:
        req = put_account_policy_request(p)
        parts = ["aws logs put-account-policy",
                 f"--policy-name {req['policyName']}",
                 f"--policy-type {req['policyType']}",
                 f"--policy-document '{req['policyDocument']}'"]
        if "selectionCriteria" in req:
            parts.append(f"--selection-criteria '{req['selectionCriteria']}'")
        parts.append("--dry-run")
        out.append(" \\\n  ".join(parts))
    return out


def load(path, key=None):
    with open(path) as fh:
        data = json.load(fh)
    if key is None:
        if not isinstance(data, list):
            raise PlanError(f"{path}: expected a JSON list of policies")
        return data
    if not isinstance(data, dict) or key not in data:
        raise PlanError(f"{path}: expected an object with a '{key}' list")
    return data[key]


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Offline what-if for CloudWatch Logs account-level retention policies.")
    ap.add_argument("groups", help="aws logs describe-log-groups output (JSON)")
    ap.add_argument("policies", help="planned policies (JSON list, see samples/)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    ap.add_argument("--dry-run-commands", action="store_true",
                    help="print the real put-account-policy --dry-run command for each policy")
    a = ap.parse_args(argv)
    try:
        groups, policies = load(a.groups, "logGroups"), load(a.policies)
        if a.dry_run_commands:
            print("\n\n".join(dry_run_commands(policies)))
            return 0
        result = plan(groups, policies)
    except (OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(result, indent=2))
    else:
        print(render(result))
    return 1 if result["shorter"] else 0


if __name__ == "__main__":
    sys.exit(main())
