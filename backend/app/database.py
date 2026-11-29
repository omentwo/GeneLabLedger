from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections.abc import Generator
from datetime import UTC, datetime
from decimal import Decimal, DecimalException
from pathlib import Path

from fastapi import Request
from sqlalchemy import DateTime, create_engine, event, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.types import TypeDecorator

logger = logging.getLogger(__name__)
_wal_degradation_logged = False
# 升级前备份在源库被 EXCLUSIVE 锁住时的熔断上限（与备份调度器同一机制）。
SCHEMA_BACKUP_LOCK_DEADLINE_SECONDS = 60


class UTCDateTime(TypeDecorator[datetime]):
    """Store UTC timestamps and always return timezone-aware UTC datetimes.

    SQLite does not preserve timezone information in its DATETIME type, so the
    offset is stripped only while binding to SQLite and restored when reading.
    Other dialects use a timezone-aware DateTime column directly.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):  # type: ignore[no-untyped-def]
        return dialect.type_descriptor(DateTime(timezone=dialect.name != "sqlite"))

    def process_bind_param(self, value: datetime | None, dialect):  # type: ignore[no-untyped-def]
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, _dialect):  # type: ignore[no-untyped-def]
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


STRICT_DECIMAL_COLLATION = "STRICT_DECIMAL"
_STRICT_NUMBER_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def strict_decimal_text(value: object) -> str | None:
    """Return validated decimal text without converting it through binary float."""
    if value is None:
        return None
    text_value = str(value).strip()
    if not _STRICT_NUMBER_PATTERN.fullmatch(text_value):
        return None
    try:
        number = Decimal(text_value)
    except DecimalException:
        return None
    return text_value if number.is_finite() else None


def compare_strict_decimals(left: str, right: str) -> int:
    """Compare validated decimal strings exactly for SQLite ordering and ranges."""
    left_number = Decimal(left)
    right_number = Decimal(right)
    return (left_number > right_number) - (left_number < right_number)


def begin_immediate_write(session: Session) -> None:
    """Reserve SQLite's write lock before reading state used by a write transaction."""
    if session.get_bind().dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")


class Database:
    def __init__(self, database_url: str) -> None:
        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self._is_memory_database = ":memory:" in database_url
        self.engine = create_engine(database_url, connect_args=connect_args)
        if database_url.startswith("sqlite"):
            event.listen(self.engine, "connect", self._enable_sqlite_foreign_keys)
        self.session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            autoflush=False,
            expire_on_commit=False,
        )

    def _enable_sqlite_foreign_keys(self, dbapi_connection: object, _: object) -> None:
        dbapi_connection.create_function(
            "strict_number",
            1,
            strict_decimal_text,
            deterministic=True,
        )
        dbapi_connection.create_collation(STRICT_DECIMAL_COLLATION, compare_strict_decimals)
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # busy_timeout 只用于普通请求：锁竞争时等待而非立即报 database is locked。
        # 注意它不能熔断 Connection.backup() 的内部重试循环（那是 P1-2，由
        # _snapshot_database 的 progress 看门狗负责）。
        cursor.execute("PRAGMA busy_timeout=5000")
        # 给 -wal 文件设膨胀上限：没有它，长期运行后 WAL 可能涨到数百 MB，
        # 拖慢打开与检查点。checkpoint 成功后多余空间会被截断回收。
        cursor.execute("PRAGMA journal_size_limit=67108864")
        global _wal_degradation_logged
        if not self._is_memory_database:
            # :memory: 库不支持 WAL（journal_mode 恒为 memory），跳过以免误报降级。
            try:
                mode = cursor.execute("PRAGMA journal_mode=WAL").fetchone()
                if not mode or str(mode[0]).lower() != "wal":
                    if not _wal_degradation_logged:
                        _wal_degradation_logged = True
                        logger.warning(
                            "SQLite WAL 模式启用失败（journal_mode=%s），已降级为原日志模式继续运行。"
                            "若数据目录位于 OneDrive/网络盘等同步位置，建议迁移到本地磁盘。",
                            mode[0] if mode else "unknown",
                        )
            except sqlite3.Error as error:
                # 其他连接正持有写事务时切换可能失败：降级为原模式即可，不影响本次连接。
                if not _wal_degradation_logged:
                    _wal_degradation_logged = True
                    logger.warning("SQLite WAL 模式设置失败（%s），本连接使用原日志模式。", error)
        cursor.close()

    def create_all(self) -> None:
        from app import models  # noqa: F401

        self.backup_sqlite_before_schema_upgrade()
        self._remove_auto_export_tables()
        self._remove_ledger_view_presets()
        self._remove_field_validation_columns()
        self._migrate_record_experiment_number_uniqueness()
        self._migrate_record_block_number()
        self._migrate_field_defaults()
        self._migrate_record_positions()
        self._migrate_project_duplicate_pathology_warning()
        self._migrate_aggregate_indexes()
        Base.metadata.create_all(self.engine)

    def _migrate_aggregate_indexes(self) -> None:
        """Create composite indexes that keep dashboard/list queries fast on big DBs.

        新库由 models.py 的 __table_args__ 建索引；这里用 CREATE INDEX IF NOT
        EXISTS 让已安装的桌面数据库升级时补齐。
        """
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            record_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'"
            ).scalar()
            if record_exists:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_record_project_dashboard "
                    "ON project_records (project_id, status, experiment_date, report_generated)"
                )
            audit_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_logs'"
            ).scalar()
            if audit_exists:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_audit_created_id ON audit_logs (created_at, id)"
                )

    @staticmethod
    def _sqlite_unique_columns(connection: Connection, table_name: str) -> set[tuple[str, ...]]:
        result: set[tuple[str, ...]] = set()
        escaped_table = table_name.replace('"', '""')
        for row in connection.exec_driver_sql(f'PRAGMA index_list("{escaped_table}")'):
            if not bool(row[2]):
                continue
            index_name = str(row[1]).replace('"', '""')
            columns = tuple(
                str(item[2]) for item in connection.exec_driver_sql(f'PRAGMA index_info("{index_name}")')
            )
            result.add(columns)
        return result

    def backup_sqlite_before_schema_upgrade(self) -> None:
        """Create one timestamped copy before an installed database is altered."""
        if self.engine.dialect.name != "sqlite":
            return
        database_name = self.engine.url.database
        if not database_name or database_name == ":memory:":
            return
        database_path = Path(database_name).resolve()
        if not database_path.is_file():
            return
        with self.engine.connect() as connection:
            field_columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(field_definitions)")
            }
            view_exists = bool(
                connection.exec_driver_sql(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_view_presets'"
                ).scalar()
            )
            auto_export_exists = bool(
                connection.exec_driver_sql(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auto_export_tasks'"
                ).scalar()
            )
            record_columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(project_records)")
            }
            record_unique_columns = self._sqlite_unique_columns(connection, "project_records")
            project_columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(projects)")
            }
        needs_validation_removal = bool(
            {"validation_mode", "validation_rules"}.intersection(field_columns)
        )
        needs_default_upgrade = bool(field_columns) and "default_value" not in field_columns
        needs_view_removal = view_exists
        needs_auto_export_removal = auto_export_exists
        needs_position_upgrade = bool(record_columns) and "position" not in record_columns
        needs_block_upgrade = bool(record_columns) and "block_number" not in record_columns
        needs_number_upgrade = any("experiment_number" in columns for columns in record_unique_columns)
        needs_duplicate_warning_upgrade = bool(project_columns) and (
            "duplicate_pathology_warning_enabled" not in project_columns
        )
        needs_upgrade = (
            needs_auto_export_removal
            or needs_validation_removal
            or needs_view_removal
            or needs_default_upgrade
            or needs_position_upgrade
            or needs_block_upgrade
            or needs_number_upgrade
            or needs_duplicate_warning_upgrade
        )
        if not needs_upgrade:
            return
        backup_dir = database_path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
        if needs_auto_export_removal:
            version = "auto-export-removal"
        elif needs_validation_removal:
            version = "field-validation-removal"
        elif needs_view_removal:
            version = "view-removal"
        elif needs_duplicate_warning_upgrade:
            version = "duplicate-warning"
        elif needs_position_upgrade:
            version = "v0.10.1"
        elif needs_block_upgrade:
            version = "v0.10.4"
        else:
            version = "v0.11.0"
        backup_path = backup_dir / f"ledger-before-{version}-{timestamp}.db"
        suffix = 1
        while backup_path.exists():
            backup_path = backup_dir / f"ledger-before-{version}-{timestamp}-{suffix}.db"
            suffix += 1
        # WAL 模式下主库文件可能缺最新事务（内容在 -wal 中），必须用在线备份 API
        # 而不是 copy 主库文件，否则升级前备份会是缺表的全损副本。backup 对 BUSY
        # 无限重试，与 _snapshot_database 相同必须挂看门狗；失败时删除半成品——
        # 这次备份正是后续改库的唯一回退手段，损坏比缺失更危险。
        deadline = time.monotonic() + SCHEMA_BACKUP_LOCK_DEADLINE_SECONDS

        def lock_watchdog(_status: int, _remaining: int, _pagecount: int) -> None:
            if time.monotonic() > deadline:
                raise RuntimeError(
                    f"升级前备份等待数据库锁超过 {SCHEMA_BACKUP_LOCK_DEADLINE_SECONDS} 秒，已中止"
                )

        source = sqlite3.connect(database_path)
        try:
            target = sqlite3.connect(backup_path)
            backup_failed = False
            try:
                source.backup(target, progress=lock_watchdog)
            except BaseException:
                backup_failed = True
                raise
            finally:
                target.close()
                if backup_failed:
                    try:
                        backup_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        finally:
            source.close()

    def _migrate_project_duplicate_pathology_warning(self) -> None:
        """Add the per-project duplicate pathology-number warning switch."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            project_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='projects'"
            ).scalar()
            if project_exists:
                columns = {str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(projects)")}
                if "duplicate_pathology_warning_enabled" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE projects ADD COLUMN "
                        "duplicate_pathology_warning_enabled BOOLEAN NOT NULL DEFAULT 1"
                    )
            record_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'"
            ).scalar()
            if record_exists:
                connection.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS ix_record_project_pathology "
                    "ON project_records (project_id, pathology_number)"
                )

    def _remove_auto_export_tables(self) -> None:
        """Drop the retired auto-export scheduler tables in desktop databases."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS auto_export_runs")
            connection.exec_driver_sql("DROP TABLE IF EXISTS auto_export_tasks")

    def _remove_ledger_view_presets(self) -> None:
        """Drop the retired named-view table in packaged desktop databases."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            connection.exec_driver_sql("DROP TABLE IF EXISTS ledger_view_presets")

    def _remove_field_validation_columns(self) -> None:
        """Remove retired configurable field-validation data from desktop databases."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            table_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='field_definitions'"
            ).scalar()
            if not table_exists:
                return
            columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(field_definitions)")
            }
            for column in ("validation_rules", "validation_mode"):
                if column in columns:
                    connection.exec_driver_sql(
                        f'ALTER TABLE field_definitions DROP COLUMN "{column}"'
                    )

    def _migrate_field_defaults(self) -> None:
        """Add field defaults to older packaged desktop databases."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            table_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='field_definitions'"
            ).scalar()
            if not table_exists:
                return
            columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(field_definitions)")
            }
            if "default_value" not in columns:
                connection.exec_driver_sql("ALTER TABLE field_definitions ADD COLUMN default_value TEXT")

    def _migrate_record_positions(self) -> None:
        """Add and backfill stable per-project row positions for packaged desktops."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            table_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'"
            ).scalar()
            if not table_exists:
                return
            columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(project_records)")
            }
            if "position" not in columns:
                connection.exec_driver_sql(
                    "ALTER TABLE project_records ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
                )
                rows = connection.execute(
                    text("SELECT id, project_id FROM project_records ORDER BY project_id, created_at, id")
                ).all()
                counters: dict[str, int] = {}
                updates = []
                for record_id, project_id in rows:
                    position = counters.get(project_id, 0) + 1
                    counters[project_id] = position
                    updates.append({"record_id": record_id, "position": position})
                if updates:
                    connection.execute(
                        text("UPDATE project_records SET position = :position WHERE id = :record_id"),
                        updates,
                    )
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_record_project_position "
                "ON project_records (project_id, position)"
            )

    def _migrate_record_block_number(self) -> None:
        """Add the optional block number to installed SQLite databases."""
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.begin() as connection:
            table_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'"
            ).scalar()
            if not table_exists:
                return
            columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(project_records)")
            }
            if "block_number" not in columns:
                connection.exec_driver_sql("ALTER TABLE project_records ADD COLUMN block_number VARCHAR(80)")
            connection.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_project_records_block_number ON project_records (block_number)"
            )

    def _migrate_record_experiment_number_uniqueness(self) -> None:
        """Remove legacy experiment-number uniqueness constraints in SQLite.

        ``create_all`` intentionally does not alter existing tables.  Ledger
        experiment numbers may repeat, so an existing local database is
        rebuilt once while preserving every row and foreign-key target.
        """
        if self.engine.dialect.name != "sqlite":
            return
        with self.engine.connect() as connection:
            table_exists = connection.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'"
            ).scalar()
            if not table_exists:
                return
            unique_columns = self._sqlite_unique_columns(connection, "project_records")
            if not any("experiment_number" in columns for columns in unique_columns):
                return
            legacy_columns = {
                str(row[1]) for row in connection.exec_driver_sql("PRAGMA table_info(project_records)")
            }
            connection.commit()
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            if bool(connection.exec_driver_sql("PRAGMA foreign_keys").scalar()):
                raise RuntimeError("无法暂停 SQLite 外键检查，数据库升级已取消")
            connection.commit()

            def source(column: str, fallback: str) -> str:
                return f'"{column}"' if column in legacy_columns else fallback

            try:
                with connection.begin():
                    connection.exec_driver_sql("DROP TABLE IF EXISTS project_records_number_new")
                    connection.exec_driver_sql(
                        """
                        CREATE TABLE project_records_number_new (
                            id VARCHAR(36) NOT NULL,
                            project_id VARCHAR(36) NOT NULL,
                            position INTEGER NOT NULL,
                            status VARCHAR(40) NOT NULL,
                            experiment_date DATE,
                            pathology_number VARCHAR(160) NOT NULL,
                            block_number VARCHAR(80),
                            experiment_number VARCHAR(80),
                            report_generated BOOLEAN DEFAULT 0 NOT NULL,
                            locked BOOLEAN NOT NULL,
                            highlight_color VARCHAR(7),
                            cell_highlight_colors JSON NOT NULL,
                            created_at DATETIME NOT NULL,
                            updated_at DATETIME NOT NULL,
                            PRIMARY KEY (id),
                            FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE RESTRICT
                        )
                        """
                    )
                    target_columns = (
                        "id",
                        "project_id",
                        "position",
                        "status",
                        "experiment_date",
                        "pathology_number",
                        "block_number",
                        "experiment_number",
                        "report_generated",
                        "locked",
                        "highlight_color",
                        "cell_highlight_colors",
                        "created_at",
                        "updated_at",
                    )
                    source_expressions = (
                        source("id", "''"),
                        source("project_id", "''"),
                        source("position", "0"),
                        source("status", "'待实验'"),
                        source("experiment_date", "NULL"),
                        source("pathology_number", "''"),
                        source("block_number", "NULL"),
                        source("experiment_number", "NULL"),
                        source("report_generated", "0"),
                        source("locked", "0"),
                        source("highlight_color", "NULL"),
                        source("cell_highlight_colors", "'{}'"),
                        source("created_at", "CURRENT_TIMESTAMP"),
                        source("updated_at", "CURRENT_TIMESTAMP"),
                    )
                    connection.exec_driver_sql(
                        "INSERT INTO project_records_number_new "
                        f"({', '.join(target_columns)}) "
                        f"SELECT {', '.join(source_expressions)} FROM project_records"
                    )
                    connection.exec_driver_sql("DROP TABLE project_records")
                    connection.exec_driver_sql(
                        "ALTER TABLE project_records_number_new RENAME TO project_records"
                    )
                    rows = connection.exec_driver_sql(
                        "SELECT id, project_id FROM project_records ORDER BY project_id, created_at, id"
                    ).all()
                    counters: dict[str, int] = {}
                    for record_id, project_id in rows:
                        position = counters.get(project_id, 0) + 1
                        counters[project_id] = position
                        connection.execute(
                            text("UPDATE project_records SET position = :position WHERE id = :record_id"),
                            {"record_id": record_id, "position": position},
                        )
                    connection.exec_driver_sql(
                        "CREATE INDEX ix_record_project_status ON project_records (project_id, status)"
                    )
                    connection.exec_driver_sql(
                        "CREATE INDEX ix_record_project_position ON project_records (project_id, position)"
                    )
                    connection.exec_driver_sql(
                        "CREATE INDEX ix_project_records_pathology_number "
                        "ON project_records (pathology_number)"
                    )
                    connection.exec_driver_sql(
                        "CREATE INDEX ix_project_records_block_number ON project_records (block_number)"
                    )
                    foreign_key_errors = connection.exec_driver_sql("PRAGMA foreign_key_check").all()
                    if foreign_key_errors:
                        raise RuntimeError(f"SQLite 外键检查失败，数据库升级已回滚：{foreign_key_errors[:3]}")
            finally:
                if connection.in_transaction():
                    connection.rollback()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()

    def dispose(self) -> None:
        self.engine.dispose()


def get_session(request: Request) -> Generator[Session]:
    database: Database = request.app.state.database
    with database.session_factory() as session:
        yield session
