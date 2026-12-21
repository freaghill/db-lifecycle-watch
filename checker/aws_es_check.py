#!/usr/bin/env python3
"""List Amazon RDS for PostgreSQL and MySQL instances in, or close to, paid extended support.

Read-only. Uses `aws rds describe-db-instances` for the inventory and `data/lifecycle.json`
for lifecycle dates and us-east-1 reference extended support prices.
"""
import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOURS_PER_MONTH = 730
LOOKAHEAD_DAYS = 365
MAX_INVENTORY_PAGES = 50
DEFAULT_DATASET = Path(__file__).resolve().parent.parent / "data" / "lifecycle.json"

ENGINES = {
    "postgres": "postgresql",
    "mysql": "mysql",
}
SERVICES = {
    "postgresql": "rds-postgresql",
    "mysql": "rds-mysql",
}
DATE_FIELDS = (
    "standard_support_end",
    "extended_support_start",
    "extended_support_billing_start",
    "extended_support_end",
)

ES_DISABLED = "open-source-rds-extended-support-disabled"

T2_VCPUS = {
    "micro": 1,
    "small": 1,
    "medium": 2,
    "large": 2,
    "xlarge": 4,
    "2xlarge": 8,
}
T3_T4_VCPUS = {
    "micro": 2,
    "small": 2,
    "medium": 2,
    "large": 2,
    "xlarge": 4,
    "2xlarge": 8,
}
M3_VCPUS = {
    "medium": 1,
    "large": 2,
    "xlarge": 4,
    "2xlarge": 8,
}
STANDARD_VCPUS = {
    "large": 2,
    "xlarge": 4,
    "2xlarge": 8,
    "3xlarge": 12,
    "4xlarge": 16,
    "6xlarge": 24,
    "8xlarge": 32,
    "10xlarge": 40,
    "12xlarge": 48,
    "16xlarge": 64,
    "24xlarge": 96,
    "32xlarge": 128,
    "48xlarge": 192,
}

IN_ES = "in-extended-support"
FROM_ES = "extended-support-from"
PAST_ES = "past-extended-support"
UNKNOWN = "unknown-version"
SUPPORTED = "supported"
STATUS_ORDER = {IN_ES: 0, FROM_ES: 1, PAST_ES: 2, UNKNOWN: 3, SUPPORTED: 4}
AFFECTED = (IN_ES, FROM_ES)

COLUMNS = [
    "instance",
    "account",
    "region",
    "engine",
    "version",
    "instance_class",
    "size",
    "status",
    "monthly_cost_usd",
    "upgrade_to",
    "notes",
]


class EnvError(Exception):
    pass


class QueryError(EnvError):
    """An AWS CLI query failure that is not about installation or login."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise EnvError(message)


def make_runner(aws_path):
    def runner(args):
        env = dict(os.environ, AWS_PAGER="")
        try:
            proc = subprocess.run(
                [aws_path, *args[1:]],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                env=env,
            )
        except OSError as e:
            raise EnvError(f"Cannot run aws ({aws_path}): {e}") from None
        return proc.returncode, proc.stdout, proc.stderr
    return runner


def run_aws(runner, args, *, region=None, profile=None):
    if args[:2] not in (["rds", "describe-db-instances"], ["sts", "get-caller-identity"]):
        raise ValueError(f"aws command not allowed: {args[:2]}")
    cmd = ["aws", *args, "--output", "json"]
    if region:
        cmd += ["--region", region]
    if profile:
        cmd += ["--profile", profile]
    return runner(cmd)


def check_auth(runner, *, region=None, profile=None):
    code, out, err = run_aws(runner, ["sts", "get-caller-identity"], region=region, profile=profile)
    if code != 0:
        text = (err or out or "").strip()
        if "must specify a region" in text.lower():
            raise EnvError("No AWS region configured. Pass --region or set AWS_DEFAULT_REGION.")
        first = text.splitlines()[0] if text else f"exit code {code}"
        raise EnvError(f"AWS authentication failed ({first}). Run 'aws sso login' or configure credentials first.")
    try:
        data = json.loads(out)
    except (json.JSONDecodeError, TypeError):
        return ""
    return str(data.get("Account") or "") if isinstance(data, dict) else ""


def describe_instances(runner, *, region=None, profile=None):
    rows, marker, seen = [], None, set()
    for _ in range(MAX_INVENTORY_PAGES):
        args = ["rds", "describe-db-instances"]
        if marker:
            args += ["--marker", marker]
        code, out, err = run_aws(runner, args, region=region, profile=profile)
        if code != 0:
            text = (err or out or "").strip()
            low = text.lower()
            if "must specify a region" in low:
                raise EnvError("No AWS region configured. Pass --region or set AWS_DEFAULT_REGION.")
            if any(k in low for k in ("unable to locate credentials", "expiredtoken", "invalidclienttokenid")):
                raise EnvError("AWS credentials are missing or expired. Run 'aws sso login' or configure credentials first.")
            first = text.splitlines()[0] if text else f"exit code {code}"
            raise QueryError(f"aws rds describe-db-instances failed: {first}")
        try:
            page = json.loads(out)
        except (json.JSONDecodeError, TypeError):
            raise QueryError("aws rds describe-db-instances returned output that is not JSON.") from None
        data = page.get("DBInstances") if isinstance(page, dict) else None
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            raise QueryError("aws rds describe-db-instances returned an unexpected shape (no 'DBInstances' list).")
        rows.extend(data)
        marker = page.get("Marker")
        if not marker:
            return rows
        if not isinstance(marker, str) or marker in seen:
            raise QueryError("aws rds describe-db-instances returned a repeated marker. Stopped paging.")
        seen.add(marker)
    raise QueryError(f"aws rds describe-db-instances returned more than {MAX_INVENTORY_PAGES} pages.")


def load_dataset(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise EnvError(f"Dataset not found: {path}. Pass --dataset PATH to lifecycle.json.") from None
    except (OSError, ValueError) as e:
        raise EnvError(f"Cannot read dataset {path}: {e}") from None
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        raise EnvError(f"Dataset {path} has no 'records' list.")
    records = {}
    for rec in data["records"]:
        if not isinstance(rec, dict) or rec.get("service") not in SERVICES.values():
            continue
        version = rec.get("major_version")
        if not isinstance(version, str) or not re.fullmatch(r"\d+(\.\d+)?", version):
            raise EnvError(f"Dataset {path} has a bad major_version: {version!r}.")
        for field in DATE_FIELDS:
            value = rec.get(field)
            if value is None:
                continue
            try:
                if not isinstance(value, str):
                    raise ValueError
                dt.date.fromisoformat(value)
            except ValueError:
                raise EnvError(f"Dataset {path} has a bad date in {rec.get('id') or version} {field}: {value!r}.") from None
        steps = rec.get("extended_support_price_steps")
        if steps is not None:
            if not isinstance(steps, list):
                raise EnvError(f"Dataset {path} has bad extended_support_price_steps in {rec.get('id') or version}.")
            for step in steps:
                if not isinstance(step, dict):
                    raise EnvError(f"Dataset {path} has a bad price step in {rec.get('id') or version}.")
                start = step.get("from")
                try:
                    if not isinstance(start, str):
                        raise ValueError
                    dt.date.fromisoformat(start)
                except ValueError:
                    raise EnvError(f"Dataset {path} has a bad price step date in {rec.get('id') or version}: {start!r}.") from None
                price = step.get("price_per_unit_hour")
                if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0:
                    raise EnvError(f"Dataset {path} has a bad price in {rec.get('id') or version}: {price!r}.")
        records[(rec["service"], version)] = rec
    if not records:
        raise EnvError(f"Dataset {path} has no AWS RDS records.")
    return records


def parse_date(value):
    return dt.date.fromisoformat(value) if value else None


def status_for(record, today):
    """Return (status, date or None)."""
    if record is None:
        return UNKNOWN, None
    sse, start, billing, end = (parse_date(record.get(f)) for f in DATE_FIELDS)
    if not any((sse, start, billing, end)):
        return SUPPORTED, None
    if end and today > end:
        return PAST_ES, end
    effective = billing or start
    if effective is None:
        return (SUPPORTED, None) if sse and today <= sse else (UNKNOWN, None)
    if today >= effective:
        return IN_ES, effective
    if (effective - today).days <= LOOKAHEAD_DAYS:
        return FROM_ES, effective
    if sse and today > sse:
        return UNKNOWN, None
    return SUPPORTED, None


def major_version(engine, inst):
    raw = (inst.get("EngineVersion") or "").strip()
    parts = raw.split(".")
    if not parts[0].isdigit():
        return raw or None
    if engine == "mysql":
        return ".".join(parts[:2]) if len(parts) >= 2 and parts[1].isdigit() else raw
    return parts[0]


def parse_vcpus(instance_class):
    m = re.fullmatch(r"db\.([a-z][a-z0-9]*)\.([a-z0-9]+)", (instance_class or "").strip().lower())
    if not m:
        return None
    family, size = m.groups()
    if family == "t2":
        return T2_VCPUS.get(size)
    if family in ("t3", "t4g"):
        return T3_T4_VCPUS.get(size)
    if family == "m3":
        return M3_VCPUS.get(size)
    if family[0] in ("m", "r", "x", "z", "c") and any(ch.isdigit() for ch in family):
        return STANDARD_VCPUS.get(size)
    return None


def version_key(version):
    return tuple(int(p) if p.isdigit() else -1 for p in version.split("."))


def upgrade_target(records, engine, today, current=None):
    service = SERVICES[engine]
    floor = version_key(current) if current else None
    best = None
    for (svc, version), rec in records.items():
        if svc != service or status_for(rec, today)[0] != SUPPORTED:
            continue
        if floor is not None and version_key(version) <= floor:
            continue
        if best is None or version_key(version) > version_key(best[0]):
            best = (version, rec)
    if best is None:
        return None
    version, rec = best
    if not any(rec.get(k) for k in DATE_FIELDS):
        return f"{version} (dates not published)"
    return version


def pick_price_step(record, status, today):
    """Return (price_per_vcpu_hour, region_reference) or (None, None)."""
    steps = (record or {}).get("extended_support_price_steps") or []
    if not steps:
        return None, None
    ordered = sorted(steps, key=lambda s: dt.date.fromisoformat(s["from"]))
    if status == IN_ES:
        active = [s for s in ordered if dt.date.fromisoformat(s["from"]) <= today]
        chosen = active[-1] if active else ordered[0]
    else:
        chosen = ordered[0]
    return float(chosen["price_per_unit_hour"]), chosen.get("region_reference")


def parse_arn_fields(arn):
    parts = (arn or "").split(":")
    if len(parts) >= 6 and parts[0] == "arn":
        return parts[3], parts[4]
    return "", ""


def instance_region(inst, default_region=""):
    arn_region, _ = parse_arn_fields(inst.get("DBInstanceArn"))
    if arn_region:
        return arn_region.strip().lower()
    az = (inst.get("AvailabilityZone") or "").strip().lower()
    if az:
        m = re.match(r"^([a-z]{2}(?:-[a-z]+)+-\d+)[a-z]$", az)
        if m:
            return m.group(1)
    return (default_region or "").strip().lower()


def instance_account(inst, default_account=""):
    _, arn_account = parse_arn_fields(inst.get("DBInstanceArn"))
    return arn_account or default_account or ""


def money(value):
    return f"{value:.2f}"


def build_rows(inventory, records, today, *, default_region="", default_account=""):
    rows = []
    for inst in inventory:
        engine = ENGINES.get((inst.get("Engine") or "").strip().lower())
        if engine is None:
            continue
        version = major_version(engine, inst)
        record = records.get((SERVICES[engine], version)) if version else None
        status, when = status_for(record, today)
        inst_class = (inst.get("DBInstanceClass") or "").strip()
        vcpus = parse_vcpus(inst_class)
        multi_az = bool(inst.get("MultiAZ"))
        stopped = (inst.get("DBInstanceStatus") or "").strip().lower() == "stopped"
        es_disabled = (inst.get("EngineLifecycleSupport") or "").strip().lower() == ES_DISABLED
        is_replica = bool((inst.get("ReadReplicaSourceDBInstanceIdentifier") or "").strip())
        region = instance_region(inst, default_region)
        account = instance_account(inst, default_account)
        notes, cost_val = [], None

        if is_replica:
            notes.append("read replica (extended support billing not stated by AWS)")
        if es_disabled:
            notes.append(f"extended support disabled ({ES_DISABLED}); AWS upgrades automatically after standard support ends")
        if status in AFFECTED and not record.get("extended_support_billing_start"):
            notes.append("billing start not published; using extended support start")
        if status in AFFECTED:
            if stopped:
                cost_val = 0.0
                notes.append("stopped instances are not billed; AWS restarts a stopped instance after 7 days")
            elif es_disabled:
                cost_val = 0.0
            elif vcpus is None:
                notes.append("cost unknown: vCPUs not found for instance class")
            else:
                price, ref_region = pick_price_step(record, status, today)
                if price is None:
                    notes.append("cost unknown: no price published for this version")
                else:
                    cost_val = vcpus * price * HOURS_PER_MONTH * (2 if multi_az else 1)
                    if region and ref_region and region != ref_region.strip().lower():
                        notes.append(f"{ref_region} reference price")
        if status == UNKNOWN:
            notes.append("no dataset record for this version" if record is None else "extended support dates not published")

        if cost_val is None:
            cost = "unknown" if status in AFFECTED else "-"
        else:
            cost = money(cost_val)
        current = version if version and re.fullmatch(r"\d+(\.\d+)?", version) else None
        target = upgrade_target(records, engine, today, current) if status != SUPPORTED else None
        rows.append({
            "instance": inst.get("DBInstanceIdentifier") or "",
            "account": account,
            "region": region,
            "engine": engine,
            "version": version or "unknown",
            "instance_class": inst_class or "unknown",
            "size": (f"{vcpus} vCPU" if vcpus is not None else "? vCPU") + (" Multi-AZ" if multi_az else ""),
            "status": f"{status} {when.isoformat()}" if status == FROM_ES else status,
            "monthly_cost_usd": cost,
            "upgrade_to": target or "-",
            "notes": "; ".join(notes),
            "_status": status,
            "_date": when,
            "_cost": cost_val,
            "_verified": record.get("verified_on") if record else None,
        })
    rows.sort(
        key=lambda r: (
            STATUS_ORDER[r["_status"]],
            r["_date"] or dt.date.max,
            r["engine"],
            r["instance"],
            r["region"],
            r["account"],
        )
    )
    return rows


def public(row):
    return {c: row[c] for c in COLUMNS}


def render_table(rows):
    if not rows:
        return ""
    headers = [c.replace("_", " ") for c in COLUMNS]
    cells = [[r[c] for c in COLUMNS] for r in rows]
    widths = [max(len(h), *(len(line[i]) for line in cells)) for i, h in enumerate(headers)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths)).rstrip()]
    lines += ["  ".join(v.ljust(w) for v, w in zip(line, widths)).rstrip() for line in cells]
    return "\n".join(lines)


def plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def total_text(rows):
    priced = [r for r in rows if r["_cost"] is not None]
    if not priced:
        return "unknown"
    return money(sum(r["_cost"] for r in priced))


def summary(rows, default_region=""):
    regions = {r["region"].strip().lower() for r in rows if r["region"]}
    if default_region and default_region.strip():
        regions.add(default_region.strip().lower())
    if regions:
        lines = [f"Scanned {plural(len(rows), 'instance')} in {plural(len(regions), 'region')}."]
    else:
        lines = [f"Scanned {plural(len(rows), 'instance')}."]
    affected = [r for r in rows if r["_status"] in AFFECTED]
    past = sum(1 for r in rows if r["_status"] == PAST_ES)
    unknown_version = sum(1 for r in rows if r["_status"] == UNKNOWN)
    if affected:
        now = [r for r in affected if r["_status"] == IN_ES]
        upcoming = [r for r in affected if r["_status"] == FROM_ES]
        parts = []
        if now:
            parts.append(f"now: {total_text(now)}")
        if upcoming:
            parts.append(f"upcoming: {total_text(upcoming)}")
        total = total_text(affected)
        total = total if total == "unknown" else f"{total} USD per month"
        lines.append(
            f"{plural(len(affected), 'affected instance')}. Estimated extended support cost: "
            f"{total} ({', '.join(parts)})."
        )
        unpriced = sum(1 for r in affected if r["_cost"] is None)
        if unpriced:
            lines.append(f"Cost is unknown for {plural(unpriced, 'affected instance')} and is not in the total.")
    elif not (past or unknown_version):
        lines.append("No affected instances: none is in extended support or starts it within 365 days.")
    else:
        lines.append("No instance is in or entering paid extended support.")
    if past or unknown_version:
        lines.append(
            f"{plural(past + unknown_version, 'instance')} need attention: {past} past the end of extended support, "
            f"{unknown_version} on versions without published dates."
        )
    return lines


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(public(r) for r in rows)


def write_json(path, rows, today):
    payload = {"today": today.isoformat(), "rows": [public(r) for r in rows]}
    Path(path).write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def check_output_path(path):
    parent = Path(path).resolve().parent
    if not parent.is_dir() or not os.access(parent, os.W_OK):
        raise EnvError(f"Cannot write {path}: folder {parent} does not exist or is not writable.")


def parse_args(argv):
    p = Parser(
        prog="aws_es_check.py",
        description="Read-only check of Amazon RDS for PostgreSQL and MySQL instances for extended support status and cost.",
    )
    p.add_argument("--today", type=dt.date.fromisoformat, help="run date, YYYY-MM-DD (default: today in UTC)")
    p.add_argument("--region", help="AWS region to query (default: AWS CLI default region)")
    p.add_argument("--profile", help="AWS CLI profile name")
    p.add_argument("--dataset", default=str(DEFAULT_DATASET), help="path to lifecycle.json (default: %(default)s)")
    p.add_argument("--csv", metavar="PATH", help="also write the rows as CSV")
    p.add_argument("--json", metavar="PATH", help="also write the rows as JSON")
    return p.parse_args(argv)


def main(argv=None, *, runner=None):
    try:
        args = parse_args(argv)
        today = args.today or dt.datetime.now(dt.timezone.utc).date()
        for out_path in (args.csv, args.json):
            if out_path:
                check_output_path(out_path)
        if runner is None:
            aws_path = shutil.which("aws")
            if aws_path is None:
                raise EnvError("aws not found. Install the AWS CLI, or run this in AWS CloudShell.")
            runner = make_runner(aws_path)
        records = load_dataset(args.dataset)
        norm_region = (args.region or "").strip().lower() or None
        account = check_auth(runner, region=norm_region, profile=args.profile)
        inventory = describe_instances(runner, region=norm_region, profile=args.profile)
    except EnvError as e:
        print(f"error: {e}", file=sys.stderr)
        return 3

    rows = build_rows(
        inventory,
        records,
        today,
        default_region=norm_region or "",
        default_account=account,
    )
    table = render_table(rows)
    if table:
        print(table)
        print()
    for line in summary(rows, default_region=norm_region or ""):
        print(line)
    verified = sorted({r["_verified"] for r in rows if r["_verified"]}) or sorted(
        {r["verified_on"] for r in records.values() if r.get("verified_on")}
    )
    when = f", verified on {verified[0]}" if verified else ""
    print(
        f"Dates: {args.dataset}{when}. Prices: {args.dataset} (us-east-1 reference prices), "
        f"USD, {HOURS_PER_MONTH} hours per month."
    )

    try:
        if args.csv:
            write_csv(args.csv, rows)
        if args.json:
            write_json(args.json, rows, today)
    except OSError as e:
        print(f"error: cannot write output file: {e}", file=sys.stderr)
        return 3
    return 1 if any(r["_status"] in AFFECTED for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
