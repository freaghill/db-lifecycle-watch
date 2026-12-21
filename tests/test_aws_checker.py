import ast
import csv
import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "checker" / "aws_es_check.py"
REAL_DATASET = ROOT / "data" / "lifecycle.json"

spec = importlib.util.spec_from_file_location("aws_es_check", SCRIPT)
chk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chk)

TODAY = dt.date(2026, 12, 21)

FROZEN_DATASET = {
    "schema_version": 1,
    "records": [
        {
            "id": "aws-rds-postgresql-11",
            "service": "rds-postgresql",
            "major_version": "11",
            "standard_support_end": "2024-02-29",
            "extended_support_start": "2024-03-01",
            "extended_support_billing_start": "2024-04-01",
            "extended_support_price_steps": [
                {"from": "2024-04-01", "price_per_unit_hour": 0.1, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
                {"from": "2026-04-01", "price_per_unit_hour": 0.2, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
            ],
            "extended_support_end": "2027-03-31",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-postgresql-13",
            "service": "rds-postgresql",
            "major_version": "13",
            "standard_support_end": "2026-02-28",
            "extended_support_start": "2026-03-01",
            "extended_support_billing_start": "2026-03-01",
            "extended_support_price_steps": [
                {"from": "2026-03-01", "price_per_unit_hour": 0.1, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
                {"from": "2028-03-01", "price_per_unit_hour": 0.2, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
            ],
            "extended_support_end": "2029-02-28",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-postgresql-14",
            "service": "rds-postgresql",
            "major_version": "14",
            "standard_support_end": "2027-02-28",
            "extended_support_start": "2027-03-01",
            "extended_support_billing_start": "2027-03-01",
            "extended_support_price_steps": [],
            "extended_support_end": "2030-02-28",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-postgresql-16",
            "service": "rds-postgresql",
            "major_version": "16",
            "standard_support_end": "2029-02-28",
            "extended_support_start": "2029-03-01",
            "extended_support_billing_start": "2029-03-01",
            "extended_support_price_steps": [],
            "extended_support_end": "2032-02-29",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-postgresql-17",
            "service": "rds-postgresql",
            "major_version": "17",
            "standard_support_end": "2030-02-28",
            "extended_support_start": "2030-03-01",
            "extended_support_billing_start": "2030-03-01",
            "extended_support_price_steps": [],
            "extended_support_end": "2033-02-28",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-mysql-8.0",
            "service": "rds-mysql",
            "major_version": "8.0",
            "standard_support_end": "2026-07-31",
            "extended_support_start": "2026-08-01",
            "extended_support_billing_start": "2026-08-01",
            "extended_support_price_steps": [
                {"from": "2026-08-01", "price_per_unit_hour": 0.1, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
                {"from": "2028-08-01", "price_per_unit_hour": 0.2, "unit": "vCPU", "currency": "USD", "region_reference": "us-east-1"},
            ],
            "extended_support_end": "2029-07-31",
            "verified_on": "2026-12-20",
        },
        {
            "id": "aws-rds-mysql-8.4",
            "service": "rds-mysql",
            "major_version": "8.4",
            "standard_support_end": "2029-07-31",
            "extended_support_start": "2029-08-01",
            "extended_support_billing_start": "2029-08-01",
            "extended_support_price_steps": [],
            "extended_support_end": "2032-07-31",
            "verified_on": "2026-12-20",
        },
    ],
}


@pytest.fixture(scope="module")
def dataset_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("aws_ds") / "lifecycle.json"
    path.write_text(json.dumps(FROZEN_DATASET), encoding="utf-8")
    return path


def instance(
    name="pg-app-1",
    engine="postgres",
    version="13.14",
    inst_class="db.m6i.large",
    region="us-east-1",
    account="123456789012",
    multi_az=False,
    status="available",
    lifecycle="open-source-rds-extended-support",
    replica_source=None,
):
    item = {
        "DBInstanceIdentifier": name,
        "DBInstanceArn": f"arn:aws:rds:{region}:{account}:db:{name}",
        "Engine": engine,
        "EngineVersion": version,
        "DBInstanceClass": inst_class,
        "AvailabilityZone": f"{region}a",
        "MultiAZ": multi_az,
        "DBInstanceStatus": status,
        "EngineLifecycleSupport": lifecycle,
    }
    if replica_source:
        item["ReadReplicaSourceDBInstanceIdentifier"] = replica_source
    return item


class FakeAws:
    def __init__(self, pages, auth_ok=True, auth_error=None, account="123456789012", describe_error=None):
        self.pages = list(pages)
        self.auth_ok = auth_ok
        self.auth_error = auth_error
        self.account = account
        self.describe_error = describe_error
        self.calls = []

    def __call__(self, args):
        self.calls.append(args)
        if args[1:3] == ["sts", "get-caller-identity"]:
            if self.auth_error is not None:
                return self.auth_error
            if not self.auth_ok:
                return 253, "", "Unable to locate credentials. You can configure credentials by running \"aws configure\"."
            return 0, json.dumps({"Account": self.account}), ""
        if args[1:3] == ["rds", "describe-db-instances"]:
            if self.describe_error is not None:
                return self.describe_error
            return 0, json.dumps(self.pages.pop(0)), ""
        raise AssertionError(f"unexpected aws call {args}")


def records():
    return {(r["service"], r["major_version"]): r for r in FROZEN_DATASET["records"]}


def rows_for(instances, today=TODAY, default_region="", default_account="123456789012"):
    return chk.build_rows(
        instances,
        records(),
        today,
        default_region=default_region,
        default_account=default_account,
    )


def run(capsys, dataset_file, pages, *extra, runner=None, today="2026-12-21"):
    runner = runner or FakeAws(pages)
    code = chk.main(["--today", today, "--dataset", str(dataset_file), *extra], runner=runner)
    return code, capsys.readouterr()


# --- acceptance & end-to-end ---

def test_mixed_instances_and_filtering(capsys, dataset_file):
    pages = [{
        "DBInstances": [
            instance("pg-11-y3", engine="postgres", version="11.22", inst_class="db.m6i.large", multi_az=True),
            instance("pg-13-y1", engine="postgres", version="13.14", inst_class="db.r6g.2xlarge", region="eu-west-1"),
            instance("pg-14-soon", engine="postgres", version="14.11", inst_class="db.m6i.large"),
            instance("my-80-y1", engine="mysql", version="8.0.35", inst_class="db.t3.medium"),
            instance("pg-16-ok", engine="postgres", version="16.3", inst_class="db.m6i.large"),
            instance("aurora-skip", engine="aurora-postgresql", version="13.14", inst_class="db.r6g.large"),
            instance("mariadb-skip", engine="mariadb", version="10.6.16", inst_class="db.m6i.large"),
        ]
    }]
    code, out = run(capsys, dataset_file, pages)
    assert code == 1
    assert "aurora-skip" not in out.out
    assert "mariadb-skip" not in out.out

    lines = out.out.splitlines()
    pg11 = next(line for line in lines if line.startswith("pg-11-y3 "))
    # PG 11 on 2026-12-21 is in Year 3 ($0.20/vCPU-hr): 2 vCPU * 2 (Multi-AZ) * 0.20 * 730 = 584.00
    assert "in-extended-support" in pg11 and "584.00" in pg11 and "2 vCPU Multi-AZ" in pg11 and "17" in pg11

    pg13 = next(line for line in lines if line.startswith("pg-13-y1 "))
    # PG 13 on 2026-12-21 is in Year 1 ($0.10/vCPU-hr): 8 vCPU * 0.10 * 730 = 584.00
    assert "in-extended-support" in pg13 and "584.00" in pg13 and "us-east-1 reference price" in pg13

    pg14 = next(line for line in lines if line.startswith("pg-14-soon "))
    # PG 14 enters extended support 2027-03-01 (within 365 days), no price steps published
    assert "extended-support-from 2027-03-01" in pg14 and "unknown" in pg14

    my80 = next(line for line in lines if line.startswith("my-80-y1 "))
    # MySQL 8.0 on 2026-12-21 is in Year 1 ($0.10/vCPU-hr): 2 vCPU * 0.10 * 730 = 146.00
    assert "in-extended-support" in my80 and "146.00" in my80 and "8.4" in my80

    pg16 = next(line for line in lines if line.startswith("pg-16-ok "))
    assert re.search(r"\bsupported\b", pg16) and "extended-support" not in pg16

    assert "Scanned 5 instances in 2 regions." in out.out
    assert "4 affected instances. Estimated extended support cost: 1314.00 USD per month (now: 1314.00, upcoming: unknown)." in out.out
    assert "Cost is unknown for 1 affected instance and is not in the total." in out.out
    assert "us-east-1 reference prices" in out.out


def test_no_instances_exit_0(capsys, dataset_file):
    code, out = run(capsys, dataset_file, [{"DBInstances": []}])
    assert code == 0
    assert "Scanned 0 instances." in out.out
    assert "No affected instances" in out.out


def test_only_supported_instances_exit_0(capsys, dataset_file):
    code, out = run(capsys, dataset_file, [{"DBInstances": [instance("pg-17", version="17.1")]}])
    assert code == 0
    assert "No affected instances" in out.out


def test_only_past_or_unknown_exit_0_with_attention_line(capsys, dataset_file):
    code, out = run(capsys, dataset_file, [{"DBInstances": [instance("pg-10", version="10.23")]}])
    assert code == 0
    assert "No instance is in or entering paid extended support." in out.out
    assert "1 instance need attention: 0 past the end of extended support, 1 on versions without published dates." in out.out


def test_csv_and_json_match_stdout(capsys, dataset_file, tmp_path):
    csv_path, json_path = tmp_path / "rds.csv", tmp_path / "rds.json"
    pages = [{
        "DBInstances": [
            instance("pg-13", engine="postgres", version="13.14", inst_class="db.m6i.large"),
            instance("my-84", engine="mysql", version="8.4.3", inst_class="db.r6g.2xlarge"),
        ]
    }]
    code, out = run(capsys, dataset_file, pages, "--csv", str(csv_path), "--json", str(json_path))
    assert code == 1
    with open(csv_path, newline="", encoding="utf-8") as f:
        csv_rows = list(csv.DictReader(f))
    json_payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert json_payload["today"] == "2026-12-21"
    assert csv_rows == json_payload["rows"]
    assert len(csv_rows) == 2

    table = out.out.split("\n\n")[0].splitlines()
    assert len(table) == 1 + len(csv_rows)
    header = table[0]
    starts = [header.index(c.replace("_", " ")) for c in chk.COLUMNS]
    for line, row in zip(table[1:], csv_rows):
        bounds = starts[1:] + [None]
        values = {c: line[a:b].strip() for c, a, b in zip(chk.COLUMNS, starts, bounds)}
        assert values == row


def test_no_files_written_without_flags(capsys, dataset_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run(capsys, dataset_file, [{"DBInstances": [instance("pg-13", version="13.14")]}])
    assert list(tmp_path.iterdir()) == []


def test_real_dataset_loads():
    recs = chk.load_dataset(REAL_DATASET)
    services = {svc for svc, _ in recs}
    assert services == {"rds-postgresql", "rds-mysql"}


def test_region_case_normalized(capsys, dataset_file):
    no_arn = instance("pg-13", version="13.14", region="us-east-1")
    del no_arn["DBInstanceArn"]
    del no_arn["AvailabilityZone"]
    pages = [{"DBInstances": [instance("pg-13-arn", version="13.14", region="us-east-1"), no_arn]}]
    code, out = run(capsys, dataset_file, pages, "--region", "US-EAST-1")
    assert code == 1
    assert "Scanned 2 instances in 1 region." in out.out
    assert "us-east-1 reference price" not in out.out.split("\n\n")[0]


# --- CLI safety & allowlist ---

def test_stdlib_imports_only():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add(node.module.split(".")[0])
    assert modules <= set(sys.stdlib_module_names)
    assert "lifecycle" not in modules


def test_aws_cli_strict_read_only_allowlist(capsys, dataset_file):
    src = SCRIPT.read_text(encoding="utf-8")
    assert src.count("subprocess.run(") == 1
    assert re.findall(r"https?://[^\s\"'/]+", src) == []

    with pytest.raises(ValueError):
        chk.run_aws(lambda a: (0, "", ""), ["rds", "delete-db-instance"])
    with pytest.raises(ValueError):
        chk.run_aws(lambda a: (0, "", ""), ["rds", "modify-db-instance"])
    with pytest.raises(ValueError):
        chk.run_aws(lambda a: (0, "", ""), ["ec2", "describe-instances"])

    runner = FakeAws([{"DBInstances": [instance()]}])
    run(capsys, dataset_file, [], "--region", "eu-central-1", "--profile", "readonly", runner=runner)
    assert [c[1:3] for c in runner.calls] == [["sts", "get-caller-identity"], ["rds", "describe-db-instances"]]
    for call in runner.calls:
        assert "--output" in call and "json" in call
        assert "--region" in call and "eu-central-1" in call
        assert "--profile" in call and "readonly" in call


# --- paging & error handling ---

def test_paging_via_marker(capsys, dataset_file):
    runner = FakeAws([
        {"DBInstances": [instance("pg-1")], "Marker": "page-2"},
        {"DBInstances": [instance("pg-2")], "Marker": "page-3"},
        {"DBInstances": [instance("pg-3")]},
    ])
    code, out = run(capsys, dataset_file, [], runner=runner)
    assert code == 1
    assert "Scanned 3 instances" in out.out
    rds_calls = [c for c in runner.calls if c[1:3] == ["rds", "describe-db-instances"]]
    assert len(rds_calls) == 3
    assert "--marker" not in rds_calls[0]
    assert rds_calls[1][rds_calls[1].index("--marker") + 1] == "page-2"
    assert rds_calls[2][rds_calls[2].index("--marker") + 1] == "page-3"


def test_repeated_marker_exit_3(capsys, dataset_file):
    runner = FakeAws([
        {"DBInstances": [instance("pg-1")], "Marker": "loop"},
        {"DBInstances": [instance("pg-2")], "Marker": "loop"},
    ])
    code, out = run(capsys, dataset_file, [], runner=runner)
    assert code == 3 and "repeated marker" in out.err


def test_too_many_pages_exit_3(capsys, dataset_file):
    pages = [{"DBInstances": [], "Marker": f"m-{i}"} for i in range(chk.MAX_INVENTORY_PAGES + 1)]
    code, out = run(capsys, dataset_file, pages)
    assert code == 3 and "more than" in out.err


def test_aws_missing_exit_3(capsys, dataset_file, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    code = chk.main(["--dataset", str(dataset_file)])
    out = capsys.readouterr()
    assert code == 3 and "aws not found" in out.err and "Traceback" not in out.err and out.out == ""


def test_auth_failure_exit_3(capsys, dataset_file):
    code, out = run(capsys, dataset_file, [], runner=FakeAws([], auth_ok=False))
    assert code == 3 and "AWS authentication failed" in out.err


def test_auth_missing_region_exit_3(capsys, dataset_file):
    runner = FakeAws([], auth_error=(253, "", "You must specify a region. You can also configure your region by running \"aws configure\"."))
    code, out = run(capsys, dataset_file, [], runner=runner)
    assert code == 3 and "--region" in out.err


def test_missing_region_exit_3(capsys, dataset_file):
    runner = FakeAws([], describe_error=(253, "", "You must specify a region. You can also configure your region by running \"aws configure\"."))
    code, out = run(capsys, dataset_file, [], runner=runner)
    assert code == 3 and "--region" in out.err


def test_bad_json_and_shape_exit_3(capsys, dataset_file):
    runner = FakeAws([], describe_error=(0, "not-json", ""))
    code, out = run(capsys, dataset_file, [], runner=runner)
    assert code == 3 and "not JSON" in out.err

    runner2 = FakeAws([{"WrongKey": []}])
    code2, out2 = run(capsys, dataset_file, [], runner=runner2)
    assert code2 == 3 and "DBInstances" in out2.err


def test_missing_and_invalid_dataset_exit_3(capsys, tmp_path):
    code = chk.main(["--dataset", str(tmp_path / "missing.json")], runner=FakeAws([]))
    assert code == 3 and "Dataset not found" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"records": [{"service": "rds-postgresql", "major_version": "13", "extended_support_price_steps": [{"from": "bad-date", "price_per_unit_hour": 0.1}]}]}))
    code2 = chk.main(["--dataset", str(bad)], runner=FakeAws([]))
    assert code2 == 3 and "bad price step date" in capsys.readouterr().err


def test_unwritable_output_path_exit_3(capsys, dataset_file, tmp_path):
    code, out = run(capsys, dataset_file, [], "--csv", str(tmp_path / "no-such-dir" / "out.csv"))
    assert code == 3 and "Cannot write" in out.err


# --- pricing steps, vCPU mapping, and AWS flags ---

def test_price_steps_year1_vs_year3():
    # RDS PG 11: Year 1-2 starts 2024-04-01 ($0.10), Year 3 starts 2026-04-01 ($0.20)
    inst = instance("pg-11", engine="postgres", version="11.22", inst_class="db.m6i.large")
    y1_row = rows_for([inst], today=dt.date(2026, 3, 31))[0]
    y3_row = rows_for([inst], today=dt.date(2026, 4, 1))[0]
    assert y1_row["monthly_cost_usd"] == "146.00"
    assert y3_row["monthly_cost_usd"] == "292.00"

    # RDS MySQL 8.0: upcoming before 2026-08-01 uses first step ($0.10), Year 3 on 2028-08-01 uses $0.20
    my_inst = instance("my-80", engine="mysql", version="8.0.35", inst_class="db.r6g.2xlarge")
    upcoming = rows_for([my_inst], today=dt.date(2026, 7, 1))[0]
    assert upcoming["status"] == "extended-support-from 2026-08-01"
    assert upcoming["monthly_cost_usd"] == "584.00"
    y3_my = rows_for([my_inst], today=dt.date(2028, 8, 1))[0]
    assert y3_my["status"] == "in-extended-support"
    assert y3_my["monthly_cost_usd"] == "1168.00"


@pytest.mark.parametrize("inst_class,expected", [
    ("db.m6i.large", 2),
    ("db.r6g.2xlarge", 8),
    ("db.t3.micro", 2),
    ("db.t3.small", 2),
    ("db.t3.medium", 2),
    ("db.t4g.micro", 2),
    ("db.t4g.2xlarge", 8),
    ("db.t2.micro", 1),
    ("db.t2.small", 1),
    ("db.t2.medium", 2),
    ("db.m3.medium", 1),
    ("db.x2g.16xlarge", 64),
    ("db.r7i.48xlarge", 192),
    ("db.c6gd.4xlarge", 16),
    ("db.serverless", None),
    ("db.custom.weird", None),
    ("", None),
])
def test_parse_vcpus(inst_class, expected):
    assert chk.parse_vcpus(inst_class) == expected


def test_unknown_instance_class_marks_unknown_cost():
    row = rows_for([instance("pg-weird", version="13.14", inst_class="db.custom.weird")])[0]
    assert row["size"] == "? vCPU"
    assert row["monthly_cost_usd"] == "unknown"
    assert "cost unknown: vCPUs not found for instance class" in row["notes"]


def test_multiaz_doubles_cost():
    single = rows_for([instance("pg-single", version="13.14", inst_class="db.m6i.large", multi_az=False)])[0]
    multi = rows_for([instance("pg-multi", version="13.14", inst_class="db.m6i.large", multi_az=True)])[0]
    assert single["size"] == "2 vCPU" and single["monthly_cost_usd"] == "146.00"
    assert multi["size"] == "2 vCPU Multi-AZ" and multi["monthly_cost_usd"] == "292.00"


def test_extended_support_disabled_noted_and_zero_cost():
    row = rows_for([
        instance("pg-optout", version="13.14", lifecycle="open-source-rds-extended-support-disabled")
    ])[0]
    assert row["status"] == "in-extended-support"
    assert row["monthly_cost_usd"] == "0.00"
    assert "open-source-rds-extended-support-disabled" in row["notes"]


def test_stopped_instance_zero_cost_and_note():
    row = rows_for([instance("pg-stopped", version="13.14", status="stopped")])[0]
    assert row["monthly_cost_usd"] == "0.00"
    assert "stopped instances are not billed" in row["notes"]
    assert "7 days" in row["notes"]


def test_read_replica_noted():
    row = rows_for([instance("pg-rr", version="13.14", replica_source="pg-primary")])[0]
    assert "read replica" in row["notes"]


def test_region_and_account_fallback_when_arn_absent():
    inst = instance("pg-no-arn", version="13.14", region="us-west-2")
    del inst["DBInstanceArn"]
    row = rows_for([inst], default_account="999999999999")[0]
    assert row["region"] == "us-west-2"
    assert row["account"] == "999999999999"
    assert "us-east-1 reference price" in row["notes"]


def test_status_boundaries():
    rec = {
        "standard_support_end": "2026-02-28",
        "extended_support_start": "2026-03-01",
        "extended_support_billing_start": "2026-03-01",
        "extended_support_end": "2029-02-28",
    }
    assert chk.status_for(rec, dt.date(2025, 2, 28)) == ("supported", None)
    assert chk.status_for(rec, dt.date(2025, 3, 1)) == ("extended-support-from", dt.date(2026, 3, 1))
    assert chk.status_for(rec, dt.date(2026, 3, 1)) == ("in-extended-support", dt.date(2026, 3, 1))
    assert chk.status_for(rec, dt.date(2029, 2, 28)) == ("in-extended-support", dt.date(2026, 3, 1))
    assert chk.status_for(rec, dt.date(2029, 3, 1)) == ("past-extended-support", dt.date(2029, 2, 28))
    assert chk.status_for(None, TODAY) == ("unknown-version", None)
