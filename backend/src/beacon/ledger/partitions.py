"""Runtime partitions of the ledger tables.

* **Per project** (``LIST``): ``ledger_p_<n>`` and ``ledger_current_p_<n>``,
  where ``n`` is the project's ``ledger_counters.partition_no``. Created by
  the project-created listener (same transaction as the project), at app
  start for projects older than the ledger, and lazily by the first append.
  Dropped (``DETACH`` + ``DROP``) when the project is deleted.
* **Per UTC day** (``RANGE``): ``ephemeral_d_<yyyymmdd>``, created ahead of
  time by the ``ledger.partitions`` job and dropped when older than
  ``BEACON_LEDGER_EPHEMERAL_RETENTION_DAYS``.

**Why the DDL is built by Postgres.** A table name is an *identifier*, and
identifiers cannot be bind parameters (``CREATE TABLE $1`` is a syntax
error): only values can. So the statement has to be assembled as text, and
assembling it with Python f-strings would be one quote away from SQL
injection. Instead Postgres builds it: ``format('%I', name)`` quotes an
identifier and ``format('%L', value)`` quotes a literal, exactly as the
server parses them. The names themselves contain only a number or a date,
never text a user chose; ``%I``/``%L`` is the second line of defence, and
the one that covers ``project_id`` in ``FOR VALUES IN (...)``.

**Locks.** Creating or dropping a partition takes a strong lock on the
parent table until the transaction commits, briefly blocking reads of every
project's ledger. Project create/delete and the nightly job are rare and
short, so that is accepted; nothing on the append path does DDL except the
very first append to a project that predates the ledger.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, projects
from beacon.auth.principals import SYSTEM
from beacon.models import LedgerCounter, Project

log = logging.getLogger(__name__)

DAY_PARTITION = re.compile(r"^ephemeral_d_(\d{8})$")
# How many days of ephemeral partitions exist ahead of today, so a worker
# that is down for a while does not send rows to the default partition.
DAYS_AHEAD = 7
# The tables partitioned per project, in the order of project_partition_names.
PARENTS = ("ledger", "ledger_current")


def project_partition_names(partition_no: int) -> tuple[str, str]:
    return f"ledger_p_{partition_no}", f"ledger_current_p_{partition_no}"


def day_partition_name(day: date) -> str:
    return f"ephemeral_d_{day:%Y%m%d}"


async def _run_ddl(db: AsyncSession, template: str, *args: str) -> None:
    """Have Postgres build a statement with ``format()``, then run it.

    ``exec_driver_sql`` sends the built text to the driver as it is.
    ``text()`` would not do: it treats ``:word`` as a bind parameter, and a
    quoted literal (a hostile project id, say) may contain a colon.
    """
    # format() is variadic, so Postgres cannot infer the arguments' type:
    # each one is cast to text.
    placeholders = ", ".join(f"CAST(:a{i} AS text)" for i in range(len(args)))
    statement = await db.scalar(
        text(f"SELECT format(CAST(:template AS text), {placeholders})"),
        {"template": template, **{f"a{i}": arg for i, arg in enumerate(args)}},
    )
    assert isinstance(statement, str)
    connection = await db.connection()
    await connection.exec_driver_sql(statement)


async def _exists(db: AsyncSession, name: str) -> bool:
    # to_regclass: the table's oid, or NULL when there is no such table.
    return await db.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": name}) is True


async def ensure_project_partitions(db: AsyncSession, project_id: str) -> int:
    """Create the project's counter row and partitions if missing; returns
    its partition number. Idempotent, and safe to run concurrently."""
    # Serialise creators of the same project (two first appends at once):
    # CREATE TABLE IF NOT EXISTS is not safe against a concurrent CREATE of
    # the same name. The lock is released at commit.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext('beacon.ledger'), hashtext(:pid))"),
        {"pid": project_id},
    )
    await db.execute(
        text(
            "INSERT INTO ledger_counters (project_id) VALUES (:pid) "
            "ON CONFLICT (project_id) DO NOTHING"
        ),
        {"pid": project_id},
    )
    partition_no = await db.scalar(
        select(LedgerCounter.partition_no).where(LedgerCounter.project_id == project_id)
    )
    assert partition_no is not None
    for parent, name in zip(PARENTS, project_partition_names(partition_no), strict=True):
        await _run_ddl(
            db,
            "CREATE TABLE IF NOT EXISTS %I PARTITION OF %I FOR VALUES IN (%L)",
            name,
            parent,
            project_id,
        )
    return partition_no


async def drop_project_partitions(db: AsyncSession, project_id: str) -> bool:
    """Drop the project's partitions and counter, and its ephemeral rows.
    False when it had none."""
    partition_no = await db.scalar(
        select(LedgerCounter.partition_no).where(LedgerCounter.project_id == project_id)
    )
    if partition_no is None:
        return False
    for parent, name in zip(PARENTS, project_partition_names(partition_no), strict=True):
        if await _exists(db, name):
            # DETACH first: the partition becomes a plain table, so DROP
            # does not need to touch the parent's other partitions.
            await _run_ddl(db, "ALTER TABLE %I DETACH PARTITION %I", parent, name)
            await _run_ddl(db, "DROP TABLE %I", name)
    # Ephemeral rows are spread over the day partitions; delete them (the
    # trigger allows a DELETE only in a maintenance transaction).
    await _maintenance(db)
    await db.execute(text("DELETE FROM ephemeral WHERE project_id = :pid"), {"pid": project_id})
    await db.execute(
        text("DELETE FROM ledger_counters WHERE project_id = :pid"), {"pid": project_id}
    )
    audit.record(db, SYSTEM, "ledger.partitions_drop", target=project_id)
    return True


async def _maintenance(db: AsyncSession) -> None:
    """Allow DELETE on the append-only tables until this transaction ends."""
    await db.execute(text("SELECT set_config('beacon.ledger_maintenance', 'on', true)"))


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(), tzinfo=UTC)
    return start, start + timedelta(days=1)


async def default_partition_rows(db: AsyncSession) -> int:
    return int(await db.scalar(text("SELECT count(*) FROM ephemeral_default")) or 0)


async def ensure_day_partition(db: AsyncSession, day: date) -> bool:
    """Create the day's ephemeral partition; True if it was created.

    If ``ephemeral_default`` already holds rows of that day (the worker was
    down), Postgres refuses to create the partition, because those rows
    would then be in the wrong place. So they are moved: the partition is
    built as a plain table, filled from the default partition, and attached.
    """
    name = day_partition_name(day)
    if await _exists(db, name):
        return False
    start_at, end_at = _bounds(day)
    # format() needs text; the queries below take the datetimes themselves.
    start, end = start_at.isoformat(), end_at.isoformat()
    stranded = await db.scalar(
        text(
            "SELECT count(*) FROM ephemeral_default "
            "WHERE recorded_at >= :start AND recorded_at < :end"
        ),
        {"start": start_at, "end": end_at},
    )
    if not stranded:
        await _run_ddl(
            db,
            "CREATE TABLE IF NOT EXISTS %I PARTITION OF ephemeral FOR VALUES FROM (%L) TO (%L)",
            name,
            start,
            end,
        )
        return True
    log.warning("moving %s rows of %s out of ephemeral_default", stranded, day)
    await _maintenance(db)
    await _run_ddl(
        db, "CREATE TABLE %I (LIKE ephemeral INCLUDING DEFAULTS INCLUDING CONSTRAINTS)", name
    )
    window = "recorded_at >= %L::timestamptz AND recorded_at < %L::timestamptz"
    await _run_ddl(
        db, f"INSERT INTO %I SELECT * FROM ephemeral_default WHERE {window}", name, start, end
    )
    await _run_ddl(db, f"DELETE FROM ephemeral_default WHERE {window}", start, end)
    await _run_ddl(
        db,
        "ALTER TABLE ephemeral ATTACH PARTITION %I FOR VALUES FROM (%L) TO (%L)",
        name,
        start,
        end,
    )
    return True


async def day_partitions(db: AsyncSession) -> dict[date, str]:
    """The existing day partitions, by day."""
    names = await db.scalars(
        text(
            "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
            "WHERE i.inhparent = 'ephemeral'::regclass"
        )
    )
    found: dict[date, str] = {}
    for name in names:
        match = DAY_PARTITION.match(name)
        if match:
            found[datetime.strptime(match.group(1), "%Y%m%d").date()] = name
    return found


async def drop_expired_days(db: AsyncSession, today: date, retention_days: int) -> list[str]:
    """Drop the day partitions older than the retention, and delete the
    same old rows from the default partition."""
    cutoff = today - timedelta(days=retention_days)
    dropped: list[str] = []
    for day, name in sorted((await day_partitions(db)).items()):
        if day < cutoff:
            await _run_ddl(db, "ALTER TABLE ephemeral DETACH PARTITION %I", name)
            await _run_ddl(db, "DROP TABLE %I", name)
            dropped.append(name)
    start, _ = _bounds(cutoff)
    await _maintenance(db)
    await db.execute(
        text("DELETE FROM ephemeral_default WHERE recorded_at < :start"),
        {"start": start},
    )
    return dropped


@dataclass
class MaintenanceReport:
    projects: list[str] = field(default_factory=list)
    created_days: list[str] = field(default_factory=list)
    dropped_days: list[str] = field(default_factory=list)
    default_rows: int = 0


async def reconcile_project_partitions(db: AsyncSession) -> list[str]:
    """Partitions for every project that has none (projects created before
    the ledger existed, or while the listener was not registered)."""
    missing = list(
        await db.scalars(
            select(Project.project_id)
            .outerjoin(LedgerCounter, LedgerCounter.project_id == Project.project_id)
            .where(LedgerCounter.project_id.is_(None))
            .order_by(Project.project_id)
        )
    )
    for project_id in missing:
        await ensure_project_partitions(db, project_id)
    return missing


async def reconcile(
    db: AsyncSession, today: date, *, days_ahead: int = DAYS_AHEAD
) -> MaintenanceReport:
    """What app start does: create whatever is missing, drop nothing."""
    report = MaintenanceReport()
    report.projects = await reconcile_project_partitions(db)
    for offset in range(days_ahead + 1):
        day = today + timedelta(days=offset)
        if await ensure_day_partition(db, day):
            report.created_days.append(day_partition_name(day))
    return report


async def maintain(
    db: AsyncSession, today: date, *, retention_days: int, days_ahead: int = DAYS_AHEAD
) -> MaintenanceReport:
    """Everything the daily job does, for the day ``today`` (a parameter, so
    tests and ``run-once --now`` choose the date instead of the clock)."""
    report = await reconcile(db, today, days_ahead=days_ahead)
    report.dropped_days = await drop_expired_days(db, today, retention_days)
    report.default_rows = await default_partition_rows(db)
    return report


# --- project lifecycle (PLAN-005 listeners, same transaction) ----------------


@projects.on_created
async def _on_project_created(db: AsyncSession, project: Project) -> None:
    await ensure_project_partitions(db, project.project_id)


@projects.on_deleted
async def _on_project_deleted(db: AsyncSession, project: Project) -> None:
    await drop_project_partitions(db, project.project_id)
