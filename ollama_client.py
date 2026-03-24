"""
Ollama client — sends schema + question to the local Ollama API and
extracts a clean SQL query from the response.

Supports both sqlcoder (uses /api/generate with special prompt format)
and general models like llama3 (uses /api/chat).

100% offline: only calls localhost:11434.
"""

import logging
import re
from typing import List, Optional, Tuple

import httpx

from config import settings
from models import TableSchema

logger = logging.getLogger(__name__)


# ── Prompt templates ──────────────────────────────────────────────────────────

# sqlcoder expects this exact format — deviating from it causes empty responses
SQLCODER_TEMPLATE = """### Instructions:
Your task is to convert a question into a SQL query, given a Postgres database schema.
Adhere to these rules:
- Deliberately go through the question and database schema word by word to answer correctly.
- Use Table Aliases to prevent ambiguity.
- Output ONLY the raw SQL query with no explanation, no markdown, no backticks.
- Write only SELECT statements. Never use INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, TRUNCATE.

### Input:
{schema_text}

### Question:
{question}

### Response:
"""

# General chat template for llama3, mistral, etc.
CHAT_SYSTEM_PROMPT = """You are an expert PostgreSQL query writer.
Convert the user's question into a valid PostgreSQL SELECT query.

Rules:
1. Output ONLY the raw SQL — no markdown, no backticks, no explanation.
2. Only SELECT statements (WITH CTEs allowed). No DDL or DML ever.
3. Use table aliases to avoid ambiguity.
4. Add LIMIT 100 if no limit is specified.
"""

CHAT_USER_TEMPLATE = """{schema_text}

Question: {question}

SQL query:"""


class OllamaClient:
    def __init__(self):
        self._base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self._timeout = settings.OLLAMA_TIMEOUT

    # ── Health ────────────────────────────────────────────────────────────────

    async def health_check(self) -> Tuple[bool, str]:
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                resp = await client.get(f"{self._base_url}/api/tags")
                resp.raise_for_status()
                models = [m["name"] for m in resp.json().get("models", [])]
                return True, f"Models available: {', '.join(models) or 'none pulled yet'}"
        except Exception as exc:
            return False, str(exc)

    # ── Main entry point ──────────────────────────────────────────────────────

    async def generate_sql(
        self,
        question: str,
        schema: List[TableSchema],
        model: Optional[str] = None,
    ) -> str:
        from database import db_manager

        model_name = model or settings.DEFAULT_MODEL
        schema_text = db_manager.schema_to_prompt_text(schema)

        # sqlcoder needs /api/generate with its special ### prompt format
        # all other models use /api/chat
        is_sqlcoder = "sqlcoder" in model_name.lower()

        if is_sqlcoder:
            raw = await self._generate(model_name, schema_text, question)
        else:
            raw = await self._chat(model_name, schema_text, question)

        logger.info(f"Ollama raw response: {raw!r}")

        if not raw:
            raise ValueError(
                "Ollama returned an empty response. "
                "Try rephrasing using your actual table/column names."
            )

        return self._extract_sql(raw)

    # ── /api/generate  (sqlcoder) ─────────────────────────────────────────────

    async def _generate(self, model: str, schema_text: str, question: str) -> str:
        prompt = SQLCODER_TEMPLATE.format(
            schema_text=schema_text,
            question=question,
        )
        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": 0.0,
                "num_predict": 512,
                "stop": ["#", "\n\n\n"],
            },
        }
        logger.info(f"Using /api/generate for model={model}")
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(f"{self._base_url}/api/generate", json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data.get("response", "").strip()

    # ── /api/chat  (llama3, mistral, etc.) ────────────────────────────────────

    async def _chat(self, model: str, schema_text: str, question: str) -> str:
        user_content = CHAT_USER_TEMPLATE.format(
            schema_text=schema_text, question=question
        )
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": CHAT_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "stream": False,
            "options": {"temperature": 0.0, "num_predict": 512},
        }
        logger.info(f"Using /api/chat for model={model}")
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(f"{self._base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data["message"]["content"].strip()

    # ── SQL extraction ────────────────────────────────────────────────────────

    @staticmethod
    def _extract_sql(text: str) -> str:
        """Strip markdown fences and preamble, return clean SQL."""
        fenced = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
        if fenced:
            return fenced.group(1).strip()

        if text.startswith("`") and text.endswith("`"):
            return text.strip("`").strip()

        match = re.search(r"\bSELECT\b", text, re.IGNORECASE)
        if match:
            return text[match.start():].strip()

        match = re.search(r"\bWITH\b", text, re.IGNORECASE)
        if match:
            return text[match.start():].strip()

        return text.strip()


ollama_client = OllamaClient()
