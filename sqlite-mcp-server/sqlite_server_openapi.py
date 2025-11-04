"""
Pure OpenAPI SQLite Database Tool Server
=========================================
Run with:
  uvicorn sqlite_server_openapi:app --host 0.0.0.0 --port 8001 --reload

Access interactive docs at: http://localhost:8001/docs
"""

import sqlite3
import json
import os
import logging
from typing import List, Dict, Any, Optional, Union
from contextlib import asynccontextmanager
from functools import lru_cache
import base64
from enum import Enum
from datetime import datetime
import re

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

DB_PATH = os.getenv("DB_PATH", "Photos.sqlite")
MAX_CONNECTIONS = max(1, int(os.getenv("MAX_CONNECTIONS", "5")))
DEFAULT_LIMIT = max(1, int(os.getenv("DEFAULT_LIMIT", "200")))
MAX_LIMIT = max(DEFAULT_LIMIT, int(os.getenv("MAX_LIMIT", "1000")))

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 70)
    logger.info("🚀 Starting Pure OpenAPI SQLite Tool Server")
    logger.info(f"📁 Database: {DB_PATH}")
    logger.info(f"✅ Interactive docs: http://0.0.0.0:8001/docs")
    logger.info("=" * 70)
    yield
    logger.info("Shutting down...")

app = FastAPI(
    title="Enhanced SQLite Database Tools",
    description="OpenAPI-compatible database query tool",
    version="1.0.0",
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class QueryRequest(BaseModel):
    sql: Union[str, List[str]] = Field(..., description="SQL query or list of queries")
    params: Optional[List[Any]] = Field(None, description="Query parameters")
    max_results: int = Field(200, description="Max results")
    include_schema: bool = Field(False, description="Include column info")

class DatabaseOverviewRequest(BaseModel):
    include_schema: bool = Field(True, description="Include schema details")
    include_samples: bool = Field(True, description="Include sample rows")
    sample_size: int = Field(5, description="Rows per table")
    tables: Optional[List[str]] = Field(None, description="Specific tables")

class SmartQueryRequest(BaseModel):
    table_name: str = Field(..., description="Table to query")
    columns: Optional[List[str]] = Field(None, description="Specific columns")
    where: Optional[str] = Field(None, description="WHERE clause")
    where_params: Optional[List[Any]] = Field(None, description="WHERE params")
    order_by: Optional[str] = Field(None, description="ORDER BY clause")
    limit: int = Field(200, description="Max results")
    offset: int = Field(0, description="Offset")
    search_term: Optional[str] = Field(None, description="Full-text search")
    date_column: Optional[str] = Field(None, description="Date column")
    start_date: Optional[str] = Field(None, description="Start date (YYYY-MM-DD)")
    end_date: Optional[str] = Field(None, description="End date (YYYY-MM-DD)")
    include_total_count: bool = Field(True, description="Include total count")

class ExploreTableRequest(BaseModel):
    table_name: str = Field(..., description="Table to explore")
    sample_size: int = Field(20, description="Sample rows")
    include_stats: bool = Field(True, description="Include statistics")

class SQLiteError(Exception):
    pass

def validate_limit(limit: int, default: int = 200) -> int:
    """Validate and constrain limit"""
    if not isinstance(limit, int) or limit < 1:
        return default
    return min(limit, MAX_LIMIT)

@lru_cache(maxsize=32)
def get_table_schema(table_name: str) -> List[Dict[str, Any]]:
    """Get cached table schema"""
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            safe_table = table_name.replace('"', '""')
            cursor.execute(f'PRAGMA table_info("{safe_table}")')
            return [dict(row) for row in cursor.fetchall()]
    except Exception as e:
        logger.warning(f"Schema error for {table_name}: {e}")
        return []

def validate_table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    """Check if table exists"""
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,)
        )
        return cursor.fetchone() is not None
    except:
        return False

def handle_binary(value: Any) -> Any:
    """Convert binary data to string or base64"""
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return f"__base64__{base64.b64encode(value).decode('ascii')}"
    return value

def row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    """Convert sqlite3.Row to dictionary"""
    result = {}
    for key in row.keys():
        result[key] = handle_binary(row[key])
    return result

@app.get("/", tags=["Info"])
async def root():
    """API information endpoint"""
    return {
        "title": "Enhanced SQLite Database Tools",
        "version": "1.0.0",
        "description": "OpenAPI-compatible database tool for OpenWebUI",
        "documentation": "/docs",
        "health": "/health",
        "database": {
            "path": DB_PATH,
            "exists": os.path.exists(DB_PATH)
        }
    }

@app.get("/health", tags=["Info"])
async def health_check():
    """Health check endpoint"""
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            return {"status": "healthy", "database": "connected"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Database error: {str(e)}")

@app.post("/query-database", tags=["Queries"], operation_id="query_database")
async def query_database(request: QueryRequest):
    """
    Execute SQL SELECT queries.

    Args:
        sql: Single query string or list of queries
        params: Query parameters
        max_results: Maximum results per query
        include_schema: Include column information

    Returns:
        JSON with query results
    """
    try:
        queries = [request.sql] if isinstance(request.sql, str) else request.sql
        params_list = [request.params or []] if isinstance(request.sql, str) else (request.params or [])
        max_results = validate_limit(request.max_results)
        results_list = []

        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            for idx, query in enumerate(queries):
                try:
                    if not query.strip().upper().startswith("SELECT"):
                        results_list.append({
                            "error": "Only SELECT queries allowed",
                            "success": False
                        })
                        continue

                    if "LIMIT" not in query.upper():
                        query = f"{query.rstrip(';')} LIMIT {max_results}"
                    else:
                        query = re.sub(
                            r'LIMIT\s+(\d+)',
                            lambda m: f'LIMIT {min(int(m.group(1)), max_results)}',
                            query,
                            flags=re.IGNORECASE
                        )

                    logger.info(f"Query {idx+1}: {query[:100]}...")
                    cursor.execute(query, params_list[idx] if idx < len(params_list) else [])
                    rows = cursor.fetchall()
                    results = [row_to_dict(row) for row in rows]

                    result_obj = {
                        "success": True,
                        "count": len(results),
                        "results": results
                    }

                    if request.include_schema and rows:
                        result_obj["columns"] = [
                            {"name": desc[0], "type": "UNKNOWN"}
                            for desc in cursor.description
                        ]

                    results_list.append(result_obj)

                except Exception as e:
                    logger.error(f"Query {idx+1} error: {e}")
                    results_list.append({
                        "error": str(e),
                        "success": False
                    })

        if isinstance(request.sql, str):
            return results_list[0] if results_list else {"error": "No results"}
        else:
            return {
                "success": True,
                "query_count": len(results_list),
                "results": results_list
            }

    except Exception as e:
        logger.error(f"Database error: {e}")
        raise HTTPException(status_code=500, detail=f"Query failed: {str(e)}")

@app.post("/database-overview", tags=["Database"], operation_id="get_database_overview")
async def database_overview(request: DatabaseOverviewRequest):
    """
    Get complete database overview with tables, schemas, and sample data.

    Returns:
        Comprehensive database information
    """
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()

            cursor.execute("PRAGMA page_count")
            page_count = cursor.fetchone()[0]
            cursor.execute("PRAGMA page_size")
            page_size = cursor.fetchone()[0]
            db_size = page_count * page_size

            if request.tables:
                placeholders = ",".join("?" * len(request.tables))
                cursor.execute(
                    f"SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
                    request.tables
                )
            else:
                cursor.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )

            table_info = []
            total_rows = 0

            for row in cursor.fetchall():
                table_name = row['name']
                safe_table = table_name.replace('"', '""')
                table_obj = {
                    "name": table_name,
                    "sql": row['sql']
                }

                try:
                    cursor.execute(f'SELECT COUNT(*) as count FROM "{safe_table}"')
                    count = cursor.fetchone()['count']
                    table_obj["row_count"] = count
                    total_rows += count

                    if request.include_schema:
                        schema = get_table_schema(table_name)
                        table_obj["columns"] = schema

                    if request.include_samples and count > 0:
                        cursor.execute(f'SELECT * FROM "{safe_table}" LIMIT {request.sample_size}')
                        table_obj["sample_data"] = [
                            row_to_dict(r) for r in cursor.fetchall()
                        ]

                    table_info.append(table_obj)

                except Exception as e:
                    logger.warning(f"Error on {table_name}: {e}")
                    table_obj["error"] = str(e)
                    table_info.append(table_obj)

            return {
                "success": True,
                "database": {
                    "path": DB_PATH,
                    "exists": os.path.exists(DB_PATH),
                    "size_bytes": db_size,
                    "size_mb": round(db_size / (1024 * 1024), 2)
                },
                "summary": {
                    "total_tables": len(table_info),
                    "total_rows": total_rows,
                    "timestamp": datetime.now().isoformat()
                },
                "tables": table_info
            }

    except Exception as e:
        logger.error(f"Overview error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/smart-query", tags=["Queries"], operation_id="smart_query")
async def smart_query(request: SmartQueryRequest):
    """
    Advanced query with filters, search, date ranges, and pagination.

    Args:
        table_name: Table to query
        columns: Specific columns (None = all)
        where: Custom WHERE clause
        search_term: Full-text search across text columns
        date_column: Column for date range filtering
        limit: Max results

    Returns:
        Query results with pagination info
    """
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            conn.row_factory = sqlite3.Row

            if not validate_table_exists(conn, request.table_name):
                raise HTTPException(status_code=404, detail=f"Table not found: {request.table_name}")

            cursor = conn.cursor()
            limit = validate_limit(request.limit)
            safe_table = request.table_name.replace('"', '""')

            if request.columns:
                col_list = ", ".join(f'"{c}"' for c in request.columns)
            else:
                col_list = "*"

            query = f'SELECT {col_list} FROM "{safe_table}"'
            params = []
            conditions = []

            if request.where:
                conditions.append(f"({request.where})")
                params.extend(request.where_params or [])

            if request.search_term:
                schema = get_table_schema(request.table_name)
                text_cols = [
                    col['name'] for col in schema
                    if col['type'].upper() in ('TEXT', 'VARCHAR', 'CHAR', '')
                ]
                if text_cols:
                    search_conditions = " OR ".join(
                        f'LOWER("{col}") LIKE LOWER(?)' for col in text_cols
                    )
                    conditions.append(f"({search_conditions})")
                    params.extend([f"%{request.search_term}%" for _ in text_cols])

            if request.date_column and request.start_date:
                end_date = request.end_date or request.start_date
                conditions.append(f'datetime("{request.date_column}") >= datetime(?)')
                conditions.append(f'datetime("{request.date_column}") < datetime(?, \'+1 day\')')
                params.extend([request.start_date, end_date])

            if conditions:
                query += " WHERE " + " AND ".join(conditions)

            if request.order_by:
                query += f" ORDER BY {request.order_by}"

            query += f" LIMIT {limit}"
            if request.offset > 0:
                query += f" OFFSET {request.offset}"

            logger.info(f"Smart query: {query[:150]}...")

            cursor.execute(query, params)
            results = [row_to_dict(row) for row in cursor.fetchall()]

            total_count = None
            if request.include_total_count:
                count_query = f'SELECT COUNT(*) as total FROM "{safe_table}"'
                if conditions:
                    count_query += " WHERE " + " AND ".join(conditions)
                cursor.execute(count_query, params)
                total_count = cursor.fetchone()['total']

            return {
                "success": True,
                "table": request.table_name,
                "count": len(results),
                "results": results,
                "pagination": {
                    "limit": limit,
                    "offset": request.offset,
                    "has_more": len(results) == limit,
                    "total": total_count
                }
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Smart query error: {e}")
        raise HTTPException(status_code=500, detail=f"Query failed: {str(e)}")

@app.post("/explore-table", tags=["Database"], operation_id="explore_table")
async def explore_table(request: ExploreTableRequest):
    """
    Quick table exploration with schema and sample data.

    Args:
        table_name: Table to explore
        sample_size: Number of sample rows
        include_stats: Include statistics

    Returns:
        Complete table information
    """
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            conn.row_factory = sqlite3.Row

            if not validate_table_exists(conn, request.table_name):
                raise HTTPException(status_code=404, detail=f"Table not found")

            cursor = conn.cursor()
            safe_table = request.table_name.replace('"', '""')

            cursor.execute(f'SELECT COUNT(*) as total FROM "{safe_table}"')
            total_rows = cursor.fetchone()['total']

            schema = get_table_schema(request.table_name)

            cursor.execute(f'SELECT * FROM "{safe_table}" LIMIT {min(request.sample_size, 100)}')
            samples = [row_to_dict(row) for row in cursor.fetchall()]

            stats = {}
            if request.include_stats and total_rows > 0:
                for col in schema:
                    col_name = col['name']
                    try:
                        cursor.execute(
                            f'SELECT COUNT(*) as nulls FROM "{safe_table}" WHERE "{col_name}" IS NULL'
                        )
                        null_count = cursor.fetchone()['nulls']

                        cursor.execute(
                            f'SELECT COUNT(DISTINCT "{col_name}") as uniques FROM "{safe_table}"'
                        )
                        unique_count = cursor.fetchone()['uniques']

                        stats[col_name] = {
                            "null_count": null_count,
                            "unique_values": unique_count
                        }
                    except:
                        pass

            return {
                "success": True,
                "table": request.table_name,
                "summary": {
                    "total_rows": total_rows,
                    "total_columns": len(schema)
                },
                "schema": schema,
                "statistics": stats if request.include_stats else None,
                "sample_data": {
                    "count": len(samples),
                    "rows": samples
                }
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Explore error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
