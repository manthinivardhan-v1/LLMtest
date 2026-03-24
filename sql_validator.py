"""
SQL Validator — the safety layer between Ollama and PostgreSQL.

Checks generated SQL for:
  1. Structural validity (must start with SELECT or WITH)
  2. Forbidden keywords (DDL, DML, admin commands)
  3. Dangerous patterns (multiple statements, comment injections)
  4. Basic syntax sanity using sqlparse
  5. Enforces a LIMIT if none present (prevents full-table dumps)

Returns (is_valid: bool, error_message: str, cleaned_sql: str)
"""

import re
from typing import Tuple

try:
    import sqlparse
    from sqlparse.sql import Statement
    from sqlparse.tokens import Keyword, DDL, DML
    HAS_SQLPARSE = True
except ImportError:
    HAS_SQLPARSE = False

# ── Allowlist / blocklist ─────────────────────────────────────────────────────

# Any SQL starting with these (after normalisation) is blocked outright
BLOCKED_START_KEYWORDS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER",
    "TRUNCATE", "REPLACE", "MERGE", "GRANT", "REVOKE",
    "EXECUTE", "EXEC", "CALL", "DO",
}

# These keywords must never appear anywhere in the query
FORBIDDEN_PATTERNS: list[Tuple[str, str]] = [
    (r"\bDROP\b",                   "DROP is not allowed"),
    (r"\bALTER\b",                  "ALTER is not allowed"),
    (r"\bCREATE\b",                 "CREATE is not allowed"),
    (r"\bINSERT\b",                 "INSERT is not allowed"),
    (r"\bUPDATE\b",                 "UPDATE is not allowed"),
    (r"\bDELETE\b",                 "DELETE is not allowed"),
    (r"\bTRUNCATE\b",               "TRUNCATE is not allowed"),
    (r"\bGRANT\b",                  "GRANT is not allowed"),
    (r"\bREVOKE\b",                 "REVOKE is not allowed"),
    (r"\bEXECUTE\b",                "EXECUTE is not allowed"),
    (r"\bpg_read_file\b",           "pg_read_file is not allowed"),
    (r"\bpg_ls_dir\b",              "pg_ls_dir is not allowed"),
    (r"\bcopy\s+\w+\s+from\b",      "COPY FROM is not allowed"),
    (r"\bcopy\s+\(.*\)\s+to\b",     "COPY TO is not allowed"),
    (r";\s*\w",                     "Multiple SQL statements are not allowed"),
    (r"--[^\n]*\bOR\b.*=",          "Suspicious comment injection detected"),
    (r"\/\*.*?\*\/",                "Block comments are not allowed"),
    (r"\bINTO\s+OUTFILE\b",         "INTO OUTFILE is not allowed"),
    (r"\bLOAD_FILE\b",              "LOAD_FILE is not allowed"),
]

# Maximum rows to return if no LIMIT is present
DEFAULT_LIMIT = 500
MAX_LIMIT = 2000


class SQLValidator:
    def validate(self, sql: str) -> Tuple[bool, str, str]:
        """
        Validate and optionally clean the given SQL string.

        Returns:
            (True, "", cleaned_sql)  — safe to execute
            (False, reason, sql)     — reject, reason explains why
        """
        if not sql or not sql.strip():
            return False, "Empty SQL generated", sql

        cleaned = sql.strip().rstrip(";")  # strip trailing semicolon

        # ── 1. Must start with SELECT or WITH ────────────────────────────────
        first_token = re.split(r"\s+", cleaned.upper())[0]
        if first_token not in ("SELECT", "WITH"):
            return (
                False,
                f"Query must start with SELECT or WITH, got '{first_token}'",
                cleaned,
            )

        # ── 2. Forbidden patterns (case-insensitive scan) ────────────────────
        upper = cleaned.upper()
        for pattern, reason in FORBIDDEN_PATTERNS:
            if re.search(pattern, upper, re.IGNORECASE | re.DOTALL):
                return False, reason, cleaned

        # ── 3. No semicolons inside the query (multiple statements) ──────────
        if ";" in cleaned:
            return False, "Semicolons inside the query are not allowed", cleaned

        # ── 4. sqlparse structural check (optional but recommended) ──────────
        if HAS_SQLPARSE:
            result = self._sqlparse_check(cleaned)
            if result is not None:
                return False, result, cleaned

        # ── 5. Inject LIMIT if absent ────────────────────────────────────────
        cleaned = self._enforce_limit(cleaned)

        return True, "", cleaned

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _sqlparse_check(sql: str) -> str | None:
        """
        Use sqlparse to detect multiple statements or DDL/DML tokens.
        Returns an error string or None if clean.
        """
        statements = sqlparse.split(sql)
        if len(statements) > 1:
            return "Multiple SQL statements detected"

        parsed = sqlparse.parse(sql)
        if not parsed:
            return "sqlparse could not parse the query"

        for stmt in parsed:
            for token in stmt.flatten():
                if token.ttype in (DDL,):
                    return f"DDL token not allowed: {token.value!r}"
                if token.ttype in (DML,) and token.value.upper() not in ("SELECT",):
                    return f"DML token not allowed: {token.value!r}"
        return None

    @staticmethod
    def _enforce_limit(sql: str) -> str:
        """
        Append LIMIT {DEFAULT_LIMIT} if no LIMIT clause is present.
        Also caps existing LIMIT values above MAX_LIMIT.
        """
        upper = sql.upper()

        limit_match = re.search(r"\bLIMIT\s+(\d+)", upper)
        if limit_match:
            existing = int(limit_match.group(1))
            if existing > MAX_LIMIT:
                # Replace the existing limit value with the cap
                sql = re.sub(
                    r"\bLIMIT\s+\d+",
                    f"LIMIT {MAX_LIMIT}",
                    sql,
                    flags=re.IGNORECASE,
                )
            return sql

        # No LIMIT found — add one
        return f"{sql} LIMIT {DEFAULT_LIMIT}"
