"""
Offline Private Text-to-SQL Pipeline
=====================================
FastAPI MCP Server: routes English queries → Ollama → SQL → PostgreSQL
All traffic stays local. No external API calls.
"""

import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from models import QueryRequest, QueryResponse, SchemaResponse, HealthResponse
from database import db_manager
from ollama_client import ollama_client
from sql_validator import SQLValidator
from config import settings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

validator = SQLValidator()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting up: connecting to Postgres and checking Ollama...")
    await db_manager.connect()
    ok, msg = await ollama_client.health_check()
    if not ok:
        logger.warning(f"Ollama not reachable at startup: {msg}")
    else:
        logger.info(f"Ollama ready: {msg}")
    yield
    logger.info("Shutting down...")
    await db_manager.disconnect()


app = FastAPI(
    title="Offline Text-to-SQL MCP Server",
    description="Convert natural-language questions into SQL queries using a local Ollama LLM. 100% offline.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


# ─── Health ──────────────────────────────────────────────────────────────────

@app.get("/health", response_model=HealthResponse, tags=["System"])
async def health():
    """Quick liveness check for the server, DB, and Ollama."""
    db_ok = await db_manager.ping()
    ollama_ok, ollama_msg = await ollama_client.health_check()
    status = "ok" if (db_ok and ollama_ok) else "degraded"
    return HealthResponse(
        status=status,
        postgres=db_ok,
        ollama=ollama_ok,
        ollama_info=ollama_msg,
    )


# ─── Schema introspection ─────────────────────────────────────────────────────

@app.get("/schema", response_model=SchemaResponse, tags=["Database"])
async def get_schema():
    """
    Fetches all table names + column definitions from the connected database.
    This schema is injected into Ollama's system prompt so the LLM knows the
    exact structure of your private data.
    """
    try:
        schema = await db_manager.get_schema()
        return SchemaResponse(tables=schema)
    except Exception as exc:
        logger.error(f"Schema fetch failed: {exc}")
        raise HTTPException(status_code=500, detail=f"Schema fetch failed: {exc}")


# ─── Main query endpoint ──────────────────────────────────────────────────────

@app.post("/query", response_model=QueryResponse, tags=["Query"])
async def query(req: QueryRequest):
    """
    Main pipeline endpoint:

    1. Fetch live DB schema
    2. Send (schema + user question) to local Ollama
    3. Validate / sanitise the generated SQL
    4. Execute against PostgreSQL
    5. Return rows + metadata
    """
    logger.info(f"Received query: {req.question!r}")

    # ── Step 1: schema ──────────────────────────────────────────
    try:
        schema = await db_manager.get_schema()
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Could not fetch schema: {exc}")

    # ── Step 2: LLM SQL generation ──────────────────────────────
    try:
        raw_sql = await ollama_client.generate_sql(
            question=req.question,
            schema=schema,
            model=req.model or settings.DEFAULT_MODEL,
        )
        logger.info(f"Ollama generated SQL: {raw_sql}")
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Ollama error: {exc}")

    # ── Step 3: validation ──────────────────────────────────────
    is_valid, error_msg, safe_sql = validator.validate(raw_sql)
    if not is_valid:
        logger.warning(f"SQL validation failed: {error_msg} | SQL: {raw_sql}")
        raise HTTPException(
            status_code=422,
            detail={
                "error": "Generated SQL failed safety validation",
                "reason": error_msg,
                "raw_sql": raw_sql,
            },
        )
    logger.info(f"Validated SQL: {safe_sql}")

    # ── Step 4: execute ─────────────────────────────────────────
    try:
        rows, col_names = await db_manager.execute_query(safe_sql)
    except Exception as exc:
        logger.error(f"Query execution failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Query execution failed: {exc}")

    # ── Step 5: respond ─────────────────────────────────────────
    return QueryResponse(
        question=req.question,
        sql=safe_sql,
        columns=col_names,
        rows=rows,
        row_count=len(rows),
    )


# ─── MCP tool manifest (compatible with Claude Desktop) ──────────────────────

@app.get("/mcp/tools", tags=["MCP"])
async def mcp_tools():
    """
    Returns a list of tools in MCP format so this server can be wired
    directly into Claude Desktop as a custom MCP server.
    """
    return {
        "tools": [
            {
                "name": "query_database",
                "description": (
                    "Ask a question in plain English about the private database. "
                    "A local Ollama LLM generates the SQL, validates it, and returns results."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "question": {
                            "type": "string",
                            "description": "The question to answer from the database.",
                        },
                        "model": {
                            "type": "string",
                            "description": "Ollama model name (default: llama3)",
                            "default": settings.DEFAULT_MODEL,
                        },
                    },
                    "required": ["question"],
                },
            },
            {
                "name": "get_schema",
                "description": "Returns the schema (tables and columns) of the private database.",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]
    }


@app.post("/mcp/call", tags=["MCP"])
async def mcp_call(request: Request):
    """
    MCP tool-call dispatcher for Claude Desktop integration.
    Handles 'query_database' and 'get_schema' tool calls.
    """
    body = await request.json()
    tool = body.get("name")
    args = body.get("arguments", {})

    if tool == "query_database":
        req = QueryRequest(question=args["question"], model=args.get("model"))
        return await query(req)

    if tool == "get_schema":
        return await get_schema()

    raise HTTPException(status_code=404, detail=f"Unknown MCP tool: {tool!r}")
