"""
Pure OpenAPI SQLite Database Tool Server
=========================================

This is a direct REST API version (NOT MCP, NOT mcpo).
Works natively with OpenWebUI without any bridges.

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
    title="SQLite DB Tools",
    description="Query SQLite databases via REST API. Supports table exploration, schema introspection, and flexible querying.",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
    openapi_tags=[
        {"name": "Query", "description": "Execute SQL queries and retrieve data"},
        {"name": "Schema", "description": "Explore database structure, tables, and schemas"}
    ],
    servers=[
        {"url": "http://192.168.1.11:8001", "description": "Production server"}
    ]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class QueryRequest(BaseModel):
    sql: Union[str, List[str]] = Field(..., description="SQL query")
    params: Optional[List[Any]] = Field(None, description="Parameters")
    max_results: int = Field(200, description="Limit", le=1000)
    include_schema: bool = Field(False, description="Add schema")

class DatabaseOverviewRequest(BaseModel):
    include_schema: bool = Field(False, description="Schema?")
    include_samples: bool = Field(False, description="Samples?")
    sample_size: int = Field(3, description="Rows", le=20)
    tables: Optional[List[str]] = Field(None, description="Tables")
    names_only: bool = Field(False, description="Names only?")

class SmartQueryRequest(BaseModel):
    table_name: str = Field(..., description="Table")
    columns: Optional[List[str]] = Field(None, description="Cols")
    where: Optional[str] = Field(None, description="WHERE")
    where_params: Optional[List[Any]] = Field(None, description="Params")
    order_by: Optional[str] = Field(None, description="ORDER BY")
    limit: int = Field(200, description="Limit", le=1000)
    offset: int = Field(0, description="Offset")
    search_term: Optional[str] = Field(None, description="Search")
    date_column: Optional[str] = Field(None, description="Date col")
    start_date: Optional[str] = Field(None, description="Start")
    end_date: Optional[str] = Field(None, description="End")
    include_total_count: bool = Field(True, description="Count?")

class ExploreTableRequest(BaseModel):
    table_name: str = Field(..., description="Table")
    sample_size: int = Field(20, description="Rows", le=50)
    include_stats: bool = Field(True, description="Stats?")

# Response Models
class TableInfo(BaseModel):
    name: str
    row_count: int

class ListTablesResponse(BaseModel):
    success: bool
    count: int
    tables: List[TableInfo]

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

@app.get("/", include_in_schema=False)
async def root():
    """API info"""
    return {
        "name": "SQLite DB Tools",
        "version": "1.0.0",
        "docs": "/docs",
        "db_exists": os.path.exists(DB_PATH)
    }

@app.get("/health", include_in_schema=False)
async def health_check():
    """Health check"""
    try:
        with sqlite3.connect(DB_PATH, check_same_thread=False, timeout=30) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1")
            return {"status": "ok"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))

@app.post("/query", tags=["Query"], operation_id="query")
async def query_database(request: QueryRequest):
    """Execute SQL SELECT queries"""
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

@app.post("/overview", tags=["Schema"], operation_id="overview")
async def database_overview(request: DatabaseOverviewRequest):
    """Get database tables and schemas"""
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
                
                if request.names_only:
                    try:
                        cursor.execute(f'SELECT COUNT(*) as count FROM "{safe_table}"')
                        count = cursor.fetchone()['count']
                        table_info.append({"name": table_name, "row_count": count})
                        total_rows += count
                    except Exception as e:
                        table_info.append({"name": table_name, "error": str(e)})
                    continue
                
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

# --- Convenience GET variants ---
@app.get("/overview", tags=["Schema"], operation_id="overview_get")
async def database_overview_get(
    include_schema: bool = False,
    include_samples: bool = False,
    sample_size: int = 3,
    names_only: bool = False,
    tables: Optional[str] = None,
):
    """GET form of /overview for tools that only support GET.
    Query parameters map to the POST body. Does not allow filtering by table list.
    """
    table_list = [t for t in (tables.split(",") if tables else []) if t.strip()]
    req = DatabaseOverviewRequest(
        include_schema=include_schema,
        include_samples=include_samples,
        sample_size=sample_size,
        tables=table_list or None,
        names_only=names_only,
    )
    return await database_overview(req)

@app.get("/tables", tags=["Schema"], operation_id="list_tables", response_model=ListTablesResponse)
async def list_tables() -> ListTablesResponse:
    """List all database tables with row counts.
    
    Returns:
        ListTablesResponse: Object containing success flag, count, and array of tables with names and row counts.
    """
    req = DatabaseOverviewRequest(names_only=True)
    resp = await database_overview(req)
    table_list = resp.get("tables", [])
    return ListTablesResponse(
        success=True,
        count=len(table_list),
        tables=[TableInfo(**t) for t in table_list]
    )

@app.get("/table/{table_name}", tags=["Schema"], operation_id="table_get")
async def explore_table_get(
    table_name: str,
    sample_size: int = 20,
    include_stats: bool = True,
):
    """GET variant of /table for easier integration.
    Example: /table/ACHANGE?sample_size=5&include_stats=false
    """
    req = ExploreTableRequest(
        table_name=table_name,
        sample_size=sample_size,
        include_stats=include_stats,
    )
    return await explore_table(req)

# --- Lightweight ping endpoint for connectivity checks ---
@app.get("/ping", include_in_schema=False)
async def ping():
    return {"pong": True, "timestamp": datetime.now().isoformat()}

# --- Basic request logging middleware (only method & path) ---
@app.middleware("http")
async def log_requests(request, call_next):
    logger.info(f"➡ {request.method} {request.url.path} from UA={request.headers.get('user-agent','?')}")
    response = await call_next(request)
    logger.info(f"⬅ {request.method} {request.url.path} status={response.status_code}")
    return response

@app.post("/query-advanced", tags=["Query"], operation_id="query_advanced")
async def smart_query(request: SmartQueryRequest):
    """Query with filters, search, dates, pagination"""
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

@app.post("/table", tags=["Schema"], operation_id="table")
async def explore_table(request: ExploreTableRequest):
    """Explore table schema and samples"""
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
