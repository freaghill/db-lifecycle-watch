# AWS RDS extended support checker

`aws_es_check.py` lists your Amazon RDS for PostgreSQL and MySQL instances. For each one it shows if the instance is in paid extended support or starts it within 365 days, an estimated monthly cost, and the newest supported version to upgrade to.

It is one Python file and uses only the standard library. It is tested on Python 3.11 and newer.

## What it reads, and what it never does

It reads:

- your AWS account ID and login state, with `aws sts get-caller-identity --output json`;
- your RDS instance list, with `aws rds describe-db-instances --output json` (paging through `Marker` when needed). It keeps only `postgres` and `mysql` instances and skips other engines such as Aurora or MariaDB;
- lifecycle dates and `us-east-1` reference extended support prices from `data/lifecycle.json` in this repository.

It never changes anything in AWS. It runs no other `aws` command, makes no network calls of its own, and sends no tracking data. It writes files only when you pass `--csv` or `--json`.

## Access

You need AWS credentials with `rds:DescribeDBInstances` permission on the target account and region (for example, the AWS managed `ReadOnlyAccess` or `AmazonRDSReadOnlyAccess` policy).

The AWS CLI (`aws`) must be installed and configured. AWS CloudShell has it ready.

## Run it

```sh
git clone https://github.com/freaghill/db-lifecycle-watch.git
cd db-lifecycle-watch
python3 checker/aws_es_check.py
```

The script looks for the dataset at `../data/lifecycle.json` next to itself. If you copy only the script, also copy `data/lifecycle.json` and pass `--dataset PATH`.

Options:

```sh
python3 checker/aws_es_check.py --region eu-west-1             # query a specific AWS region
python3 checker/aws_es_check.py --profile prod-readonly        # use a named AWS CLI profile
python3 checker/aws_es_check.py --csv rds.csv --json rds.json
python3 checker/aws_es_check.py --today 2027-01-15             # status and price step as of another day
python3 checker/aws_es_check.py --dataset path/to/lifecycle.json
```

Exit codes:

- `0`: it ran, and no instance is in extended support or starts it within 365 days.
- `1`: it ran, and at least one instance is in extended support or starts it within 365 days. You can use this to fail a CI job as a reminder.
- `3`: a problem with the environment, for example `aws` is missing, credentials are missing or expired, no region is set, or the dataset is not found.

Instances past the end of extended support, and instances on versions without published dates, are shown and counted in a "need attention" summary line, but they do not change the exit code.

## Status values

- `in-extended-support`: billing has started. If billing start is not published, extended support has started.
- `extended-support-from <date>`: billing (or extended support) starts within 365 days.
- `past-extended-support`: extended support has ended.
- `supported`: standard support has not ended, or the version has no published dates yet.
- `unknown-version`: the dataset has no record for this version, or standard support has ended and no extended support date is published.

Cost is shown only for the first two.

`upgrade to` is the newest supported version of the same engine that is newer than the instance's version. Getting there may need more than one major version step. Supported instances show `-`.

## Assumptions

- A month is 730 hours.
- Prices come from `extended_support_price_steps` in `data/lifecycle.json`, which are `us-east-1` list prices in USD per vCPU-hour. Prices in other AWS regions can differ; rows outside `us-east-1` carry the note `us-east-1 reference price`.
- For instances in `in-extended-support`, the script picks the active price step as of `--today` (Year 1-2 rate before the Year 3 step date, Year 3 rate from that date on). For instances in `extended-support-from`, it uses the first published step. When no price steps are published for a version, the cost shows as `unknown`.
- Cost is vCPUs x price x 730.
- Multi-AZ instances (`MultiAZ: true`): the cost is doubled, because AWS bills the standby instance vCPUs too.
- Extended support disabled (`EngineLifecycleSupport` set to `open-source-rds-extended-support-disabled`): noted on the row and shown with `0.00` extended support cost. AWS starts an automatic major version upgrade after standard support ends.
- Stopped instances (`DBInstanceStatus` is `stopped`): cost shows as `0.00` with a note. AWS restarts a stopped RDS instance after 7 days.
- Read replicas (`ReadReplicaSourceDBInstanceIdentifier` set): noted on the row, since AWS does not state read replica extended support billing on the charges page.
- vCPUs come from a built-in table of common RDS `DBInstanceClass` sizes (such as `db.m6i.large` = 2, `db.r6g.2xlarge` = 8, `db.t3.micro`/`small`/`medium` = 2). Unknown classes show `? vCPU` and `unknown` cost.

## Where the dates and prices come from

All dates and prices come from `data/lifecycle.json`. Each record lists its sources and a `verified_on` date, and the script prints the oldest `verified_on` it used. See `data/README.md` for the fields and how the data is checked. The script contains no dates or prices of its own.
