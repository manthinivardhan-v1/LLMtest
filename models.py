"""
Pydantic request/response models.
"""

from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, description="Plain-English question")
    model: Optional[str] = Field(None, description="Ollama model override (default from .env)")

    class Config:
        json_schema_extra = {
            "example": {
                "question": "Show me the top 5 customers by total purchase amount",
            }
        }


class QueryResponse(BaseModel):
    question: str
    sql: str
    columns: List[str]
    rows: List[List[Any]]
    row_count: int


class TableColumn(BaseModel):
    column_name: str
    data_type: str
    is_nullable: str


class TableSchema(BaseModel):
    table_name: str
    columns: List[TableColumn]


class SchemaResponse(BaseModel):
    tables: List[TableSchema]


class HealthResponse(BaseModel):
    status: str
    postgres: bool
    ollama: bool
    ollama_info: str
