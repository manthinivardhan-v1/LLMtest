# Offline Private Text-to-SQL Pipeline

A fully offline, zero-cloud pipeline that converts plain-English questions into PostgreSQL queries using a local Ollama LLM, then executes them against your private database.

```
User question (English)
        │
        ▼
FastAPI MCP Server
        │
        ▼
Ollama (local LLM: llama3)
        │  generates SQL
        ▼
SQL Validator (safety layer)
        │  blocks DDL/DML, injection, multi-statements
        ▼
PostgreSQL (your private DB)
        │  executes SELECT
        ▼
JSON results returned
```

**Nothing leaves your machine.** No OpenAI, no Anthropic, no external APIs.

---

## Prerequisites

| Tool | Version | Install |
|------|---------|---------|
| Python | 3.11+ | python.org |
| PostgreSQL | 13+ | postgresql.org |
| Ollama | latest | [ollama.ai](https://ollama.ai) |

---

## Setup

### 1. Clone & install

```bash
git clone <this-repo>
cd offline-sql-pipeline
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure

```bash
cp .env.example .env
```

Edit `.env` with your Postgres credentials:

```env
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=mydb
POSTGRES_USER=postgres
POSTGRES_PASSWORD=your_password
POSTGRES_SCHEMA=public

OLLAMA_BASE_URL=http://localhost:11434
DEFAULT_MODEL=llama3
```

### 3. Pull the Ollama model

```bash
ollama pull llama3
# or use a code-focused model for better SQL:
ollama pull sqlcoder
```

### 4. Start the server

```bash
bash scripts/start.sh
# or directly:
uvicorn app.main:app --reload
```

Open http://localhost:8000/docs for the interactive API.

---

## Using the API

### Ask a question

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"question": "Show the top 10 customers by total order value"}'
```

Response:

```json
{
  "question": "Show the top 10 customers by total order value",
  "sql": "SELECT c.id, c.name, SUM(o.total) AS total_value FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id, c.name ORDER BY total_value DESC LIMIT 10",
  "columns": ["id", "name", "total_value"],
  "rows": [[1, "Acme Corp", 45200.00], ...],
  "row_count": 10
}
```

### Inspect schema

```bash
curl http://localhost:8000/schema
```

### Health check

```bash
curl http://localhost:8000/health
```

---

## Claude Desktop Integration (MCP)

Add to your `claude_desktop_config.json` (usually `~/.config/claude/`):

```json
{
  "mcpServers": {
    "offline-sql-pipeline": {
      "command": "uvicorn",
      "args": ["app.main:app", "--host", "127.0.0.1", "--port", "8000"],
      "cwd": "/absolute/path/to/offline-sql-pipeline",
      "env": {
        "POSTGRES_HOST": "localhost",
        "POSTGRES_DB": "mydb",
        "POSTGRES_USER": "postgres",
        "POSTGRES_PASSWORD": "your_password"
      }
    }
  }
}
```

Claude Desktop will then show two tools: `query_database` and `get_schema`.

---

## Running Tests

```bash
bash scripts/run_tests.sh

# or directly:
pytest tests/ -v

# validator only:
pytest tests/ -v -k "validator"

# extraction only:
pytest tests/ -v -k "extract"
```

Expected output:
```
tests/test_pipeline.py::TestSQLValidatorAllowed::test_simple_select PASSED
tests/test_pipeline.py::TestSQLValidatorAllowed::test_cte_allowed PASSED
...
tests/test_pipeline.py::TestSQLValidatorBlocked::test_drop_rejected PASSED
tests/test_pipeline.py::TestSQLValidatorBlocked::test_multi_statement_rejected PASSED
...
35 passed in 1.2s
```

---

## Security model

The validator enforces these rules before any SQL reaches Postgres:

| Check | What it does |
|-------|-------------|
| Keyword allowlist | Only `SELECT` / `WITH` allowed as first token |
| DDL block | `DROP`, `CREATE`, `ALTER`, `TRUNCATE` always rejected |
| DML block | `INSERT`, `UPDATE`, `DELETE` always rejected |
| Admin block | `GRANT`, `REVOKE`, `COPY`, `pg_read_file` rejected |
| Multi-statement | Semicolons inside queries rejected |
| Block comments | `/* ... */` rejected (injection vector) |
| LIMIT cap | Uncapped queries get LIMIT 500; max allowed is 2000 |
| sqlparse check | Structural token scan as secondary layer |

Additionally, you should run Postgres with a read-only role:

```sql
CREATE ROLE readonly_user WITH LOGIN PASSWORD 'strong_password';
GRANT CONNECT ON DATABASE mydb TO readonly_user;
GRANT USAGE ON SCHEMA public TO readonly_user;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO readonly_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO readonly_user;
```

Then set `POSTGRES_USER=readonly_user` in `.env`.

---

## Choosing an Ollama model

| Model | Size | SQL quality | Notes |
|-------|------|-------------|-------|
| `llama3` | 4.7 GB | Good | Best general model, good SQL |
| `sqlcoder` | 7B | Excellent | Fine-tuned specifically for SQL |
| `codellama` | 7B | Very good | Strong on code & SQL |
| `mistral` | 4.1 GB | Good | Fast, lower RAM |
| `phi3` | 2.3 GB | Decent | Lightweight option |

For best results: `ollama pull sqlcoder`

---

## Project structure

```
offline-sql-pipeline/
├── app/
│   ├── main.py           FastAPI app + MCP endpoints
│   ├── models.py         Pydantic request/response models
│   ├── config.py         Settings from .env
│   ├── database.py       Async PostgreSQL manager (asyncpg)
│   ├── ollama_client.py  Local LLM client + SQL extraction
│   └── sql_validator.py  Safety / validation layer
├── tests/
│   └── test_pipeline.py  Full unit + integration test suite
├── scripts/
│   ├── start.sh          Start server
│   └── run_tests.sh      Run all tests
├── config/
│   └── claude_desktop_config.json  MCP config for Claude Desktop
├── .env.example
├── requirements.txt
└── README.md
```
