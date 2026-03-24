"""
Async PostgreSQL connection manager using asyncpg.
Provides schema introspection and safe query execution.
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

import asyncpg

from config import settings
from models import TableColumn, TableSchema

logger = logging.getLogger(__name__)


class DatabaseManager:
    def __init__(self):
        self._pool: Optional[asyncpg.Pool] = None

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def connect(self):
        """Create the connection pool."""
        try:
            self._pool = await asyncpg.create_pool(
                dsn=settings.postgres_dsn,
                min_size=2,
                max_size=10,
                command_timeout=60,
            )
            logger.info("PostgreSQL connection pool created.")
        except Exception as exc:
            logger.error(f"Failed to create DB pool: {exc}")
            raise

    async def disconnect(self):
        if self._pool:
            await self._pool.close()
            logger.info("PostgreSQL pool closed.")

    async def ping(self) -> bool:
        """Return True if the DB is reachable."""
        try:
            async with self._pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            return True
        except Exception:
            return False

    # ── Schema introspection ──────────────────────────────────────────────────

    async def get_schema(self) -> List[TableSchema]:
        """
        Returns every user table in the configured schema with column
        names, data types, and nullability — used to build the LLM prompt.
        """
        query = """
            SELECT
                t.table_name,
                c.column_name,
                c.data_type,
                c.is_nullable
            FROM information_schema.tables t
            JOIN information_schema.columns c
                ON c.table_name = t.table_name
               AND c.table_schema = t.table_schema
            WHERE t.table_schema = $1
              AND t.table_type = 'BASE TABLE'
            ORDER BY t.table_name, c.ordinal_position
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(query, settings.POSTGRES_SCHEMA)

        # Group columns by table
        tables: Dict[str, TableSchema] = {}
        for row in rows:
            tname = row["table_name"]
            if tname not in tables:
                tables[tname] = TableSchema(table_name=tname, columns=[])
            tables[tname].columns.append(
                TableColumn(
                    column_name=row["column_name"],
                    data_type=row["data_type"],
                    is_nullable=row["is_nullable"],
                )
            )

        return list(tables.values())

    def schema_to_prompt_text(self, schema: List[TableSchema]) -> str:
        """Render the schema as a concise text block for the LLM system prompt."""
        lines = ["Database schema (PostgreSQL):", ""]
        for table in schema:
            cols = ", ".join(
                f"{c.column_name} {c.data_type.upper()}"
                + ("" if c.is_nullable == "NO" else " NULL")
                for c in table.columns
            )
            lines.append(f"  TABLE {table.table_name} ({cols})")
        return "\n".join(lines)

    # ── Query execution ───────────────────────────────────────────────────────

    async def execute_query(
        self, sql: str
    ) -> Tuple[List[List[Any]], List[str]]:
        """
        Execute a SELECT query.
        Returns (rows as list-of-lists, column names).
        Raises on any DB error — callers decide how to surface it.
        """
        async with self._pool.acquire() as conn:
            # Set search_path so unqualified table names resolve correctly
            await conn.execute(f"SET search_path TO {settings.POSTGRES_SCHEMA}")
            result = await conn.fetch(sql)

        if not result:
            return [], []

        col_names = list(result[0].keys())
        rows = [list(row.values()) for row in result]
        return rows, col_names


# Singleton
db_manager = DatabaseManager()
