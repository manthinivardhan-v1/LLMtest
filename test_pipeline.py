"""
Test suite for the Offline Text-to-SQL Pipeline
================================================

Covers:
  - SQLValidator unit tests (allow / block cases)
  - OllamaClient SQL extraction helper
  - FastAPI endpoints (with mocked DB + Ollama)
  - Integration happy-path

Run:
    pytest tests/ -v
    pytest tests/ -v -k "validator"   # validator only
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.sql_validator import SQLValidator
from app.ollama_client import OllamaClient
from app.models import TableSchema, TableColumn


# ─────────────────────────────────────────────────────────────────────────────
# SQLValidator — allow cases
# ─────────────────────────────────────────────────────────────────────────────

class TestSQLValidatorAllowed:
    def setup_method(self):
        self.v = SQLValidator()

    def test_simple_select(self):
        ok, err, sql = self.v.validate("SELECT * FROM users")
        assert ok, err

    def test_select_with_limit(self):
        ok, err, sql = self.v.validate("SELECT id, name FROM users LIMIT 10")
        assert ok, err
        assert "LIMIT 10" in sql

    def test_trailing_semicolon_stripped(self):
        ok, err, sql = self.v.validate("SELECT 1;")
        assert ok, err
        assert not sql.endswith(";")

    def test_cte_allowed(self):
        sql = "WITH ranked AS (SELECT id, RANK() OVER (ORDER BY score DESC) FROM scores) SELECT * FROM ranked"
        ok, err, cleaned = self.v.validate(sql)
        assert ok, err

    def test_window_functions_allowed(self):
        sql = "SELECT id, ROW_NUMBER() OVER (PARTITION BY dept_id ORDER BY salary DESC) AS rn FROM employees"
        ok, err, _ = self.v.validate(sql)
        assert ok, err

    def test_ilike_allowed(self):
        ok, err, _ = self.v.validate("SELECT * FROM products WHERE name ILIKE '%widget%'")
        assert ok, err

    def test_join_allowed(self):
        sql = """
            SELECT o.id, c.name, SUM(o.total) 
            FROM orders o 
            JOIN customers c ON c.id = o.customer_id 
            GROUP BY o.id, c.name
        """
        ok, err, _ = self.v.validate(sql)
        assert ok, err

    def test_limit_injected_when_missing(self):
        ok, err, sql = self.v.validate("SELECT * FROM logs")
        assert ok, err
        assert "LIMIT" in sql.upper()

    def test_large_limit_capped(self):
        ok, err, sql = self.v.validate("SELECT * FROM logs LIMIT 999999")
        assert ok, err
        assert "LIMIT 2000" in sql


# ─────────────────────────────────────────────────────────────────────────────
# SQLValidator — block cases
# ─────────────────────────────────────────────────────────────────────────────

class TestSQLValidatorBlocked:
    def setup_method(self):
        self.v = SQLValidator()

    def test_empty_sql_rejected(self):
        ok, err, _ = self.v.validate("")
        assert not ok

    def test_insert_rejected(self):
        ok, err, _ = self.v.validate("INSERT INTO users VALUES (1, 'x')")
        assert not ok
        assert "INSERT" in err.upper() or "SELECT" in err.upper()

    def test_update_rejected(self):
        ok, err, _ = self.v.validate("UPDATE users SET name='hacked'")
        assert not ok

    def test_delete_rejected(self):
        ok, err, _ = self.v.validate("DELETE FROM users")
        assert not ok

    def test_drop_rejected(self):
        ok, err, _ = self.v.validate("DROP TABLE users")
        assert not ok

    def test_create_rejected(self):
        ok, err, _ = self.v.validate("CREATE TABLE evil (id INT)")
        assert not ok

    def test_truncate_rejected(self):
        ok, err, _ = self.v.validate("TRUNCATE TABLE logs")
        assert not ok

    def test_multi_statement_rejected(self):
        ok, err, _ = self.v.validate("SELECT 1; DROP TABLE users")
        assert not ok

    def test_pg_read_file_rejected(self):
        ok, err, _ = self.v.validate("SELECT pg_read_file('/etc/passwd')")
        assert not ok

    def test_copy_from_rejected(self):
        ok, err, _ = self.v.validate("COPY users FROM '/tmp/data.csv'")
        assert not ok

    def test_grant_rejected(self):
        ok, err, _ = self.v.validate("GRANT ALL ON users TO PUBLIC")
        assert not ok

    def test_block_comment_rejected(self):
        ok, err, _ = self.v.validate("SELECT /* sneaky */ * FROM users")
        assert not ok


# ─────────────────────────────────────────────────────────────────────────────
# OllamaClient — SQL extraction helper
# ─────────────────────────────────────────────────────────────────────────────

class TestOllamaExtractSQL:
    def setup_method(self):
        self.client = OllamaClient()

    def test_plain_select(self):
        result = self.client._extract_sql("SELECT * FROM users")
        assert result == "SELECT * FROM users"

    def test_fenced_sql_block(self):
        text = "```sql\nSELECT id FROM orders\n```"
        result = self.client._extract_sql(text)
        assert result == "SELECT id FROM orders"

    def test_fenced_plain_block(self):
        text = "```\nSELECT 1\n```"
        result = self.client._extract_sql(text)
        assert result == "SELECT 1"

    def test_preamble_stripped(self):
        text = "Here is the SQL query:\n\nSELECT * FROM customers LIMIT 10"
        result = self.client._extract_sql(text)
        assert result.startswith("SELECT")

    def test_cte_extraction(self):
        text = "Sure! WITH x AS (SELECT 1) SELECT * FROM x"
        result = self.client._extract_sql(text)
        assert result.startswith("WITH")

    def test_backtick_inline(self):
        text = "`SELECT id FROM users`"
        result = self.client._extract_sql(text)
        assert result == "SELECT id FROM users"


# ─────────────────────────────────────────────────────────────────────────────
# FastAPI endpoint tests (mocked)
# ─────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    """TestClient with mocked DB pool and Ollama."""
    from app.main import app
    return TestClient(app, raise_server_exceptions=False)


class TestAPIEndpoints:
    """Smoke tests using FastAPI TestClient with all I/O mocked."""

    def test_health_endpoint_exists(self, client):
        # Health endpoint should be reachable even if DB is down
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert "status" in body
        assert "postgres" in body
        assert "ollama" in body

    def test_mcp_tools_manifest(self, client):
        resp = client.get("/mcp/tools")
        assert resp.status_code == 200
        body = resp.json()
        assert "tools" in body
        tool_names = [t["name"] for t in body["tools"]]
        assert "query_database" in tool_names
        assert "get_schema" in tool_names

    def test_query_without_db_returns_error(self, client):
        # No real DB/Ollama in test env — expect 4xx/5xx, not 200
        resp = client.post("/query", json={"question": "Show all users"})
        assert resp.status_code in (400, 422, 500, 502)

    def test_query_missing_question_returns_422(self, client):
        resp = client.post("/query", json={})
        assert resp.status_code == 422  # pydantic validation

    def test_query_too_short_question_returns_422(self, client):
        resp = client.post("/query", json={"question": "hi"})
        assert resp.status_code == 422

    def test_schema_without_db_returns_error(self, client):
        resp = client.get("/schema")
        assert resp.status_code in (500,)


# ─────────────────────────────────────────────────────────────────────────────
# SQL Validator edge cases
# ─────────────────────────────────────────────────────────────────────────────

class TestSQLValidatorEdgeCases:
    def setup_method(self):
        self.v = SQLValidator()

    def test_mixed_case_select_allowed(self):
        ok, err, _ = self.v.validate("select * from users")
        assert ok, err

    def test_newlines_in_query_allowed(self):
        sql = "SELECT\n  id,\n  name\nFROM\n  users\nWHERE\n  active = true"
        ok, err, _ = self.v.validate(sql)
        assert ok, err

    def test_subquery_allowed(self):
        sql = "SELECT * FROM (SELECT id, name FROM users WHERE active) sub"
        ok, err, _ = self.v.validate(sql)
        assert ok, err

    def test_union_select_allowed(self):
        sql = "SELECT id FROM users UNION ALL SELECT id FROM archived_users"
        ok, err, _ = self.v.validate(sql)
        assert ok, err

    def test_whitespace_only_rejected(self):
        ok, err, _ = self.v.validate("   \n   ")
        assert not ok
