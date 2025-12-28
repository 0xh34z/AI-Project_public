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
import secrets
from typing import List, Dict, Any, Optional, Union
from contextlib import asynccontextmanager
from functools import lru_cache
import base64
from enum import Enum
from datetime import datetime
import re
from zoneinfo import ZoneInfo

import aiosqlite
from fastapi import FastAPI, HTTPException, Depends, Security, status, File, UploadFile, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from config import settings
from auth import get_api_key
from db_manager import router as db_manager_router

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Database Dependency
async def get_db():
    async with aiosqlite.connect(settings.db_path) as db:
        db.row_factory = aiosqlite.Row
        yield db

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 70)
    logger.info("🚀 Starting Pure OpenAPI SQLite Tool Server")
    logger.info(f"📁 Database: {settings.db_path}")
    
    if not settings.api_key:
        generated_key = secrets.token_urlsafe(32)
        settings.api_key = generated_key
        logger.warning(f"🔑 NO API KEY SET! Generated temporary key: {generated_key}")
        logger.warning("👉 Please set API_KEY in environment variables for persistence.")
    else:
        logger.info("🔒 API Key authentication enabled")
        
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
    ]
)

app.include_router(db_manager_router)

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
    convert_core_data_timestamps: Optional[List[str]] = Field(None, description="Columns with Core Data timestamps to convert")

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
    return min(limit, settings.max_limit)

async def get_table_schema(db: aiosqlite.Connection, table_name: str) -> List[Dict[str, Any]]:
    """Get table schema"""
    try:
        safe_table = table_name.replace('"', '""')
        async with db.execute(f'PRAGMA table_info("{safe_table}")') as cursor:
            rows = await cursor.fetchall()
            return [dict(row) for row in rows]
    except Exception as e:
        logger.warning(f"Schema error for {table_name}: {e}")
        return []

async def validate_table_exists(db: aiosqlite.Connection, table_name: str) -> bool:
    """Check if table exists"""
    try:
        async with db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,)
        ) as cursor:
            return await cursor.fetchone() is not None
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

def convert_core_data_timestamp(timestamp: Union[int, float]) -> str:
    """
    Convert Core Data timestamp (seconds since 2001-01-01) to human-readable date in Amsterdam timezone.
    Core Data timestamps are 978307200 seconds ahead of Unix timestamps.
    Automatically handles winter (UTC+1) and summer (UTC+2) time.
    
    Args:
        timestamp: Core Data timestamp (can be int or float)
        
    Returns:
        ISO format datetime string in Amsterdam timezone
    """
    if isinstance(timestamp, (int, float)):
        # Core Data offset: seconds between 1970-01-01 and 2001-01-01
        CORE_DATA_EPOCH_OFFSET = 978307200
        unix_timestamp = timestamp + CORE_DATA_EPOCH_OFFSET
        # Convert to Amsterdam timezone (handles DST automatically)
        dt_utc = datetime.fromtimestamp(unix_timestamp, tz=ZoneInfo("UTC"))
        dt_amsterdam = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
        return dt_amsterdam.isoformat()
    return str(timestamp)

def row_to_dict(row: aiosqlite.Row) -> Dict[str, Any]:
    """Convert aiosqlite.Row to dictionary"""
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
        "db_exists": os.path.exists(settings.db_path),
        "auth_enabled": settings.api_key is not None
    }

@app.get("/health", include_in_schema=False)
async def health_check():
    """Health check"""
    try:
        async with aiosqlite.connect(settings.db_path) as db:
            await db.execute("SELECT 1")
            return {"status": "ok"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=str(e))

@app.post("/query", tags=["Query"], operation_id="query")
async def query_database(request: QueryRequest, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """Execute SQL SELECT queries"""
    try:
        queries = [request.sql] if isinstance(request.sql, str) else request.sql
        params_list = [request.params or []] if isinstance(request.sql, str) else (request.params or [])
        max_results = validate_limit(request.max_results)
        results_list = []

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
                
                async with db.execute(query, params_list[idx] if idx < len(params_list) else []) as cursor:
                    rows = await cursor.fetchall()
                    results = [row_to_dict(row) for row in rows]
                    
                    # Convert Core Data timestamps if requested
                    if request.convert_core_data_timestamps:
                        for result in results:
                            for col in request.convert_core_data_timestamps:
                                if col in result and result[col] is not None:
                                    try:
                                        result[f"{col}_human_readable"] = convert_core_data_timestamp(result[col])
                                    except:
                                        pass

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
async def database_overview(request: DatabaseOverviewRequest, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """Get database tables and schemas"""
    try:
        async with db.execute("PRAGMA page_count") as cursor:
            page_count = (await cursor.fetchone())[0]
        async with db.execute("PRAGMA page_size") as cursor:
            page_size = (await cursor.fetchone())[0]
        db_size = page_count * page_size

        if request.tables:
            placeholders = ",".join("?" * len(request.tables))
            async with db.execute(
                f"SELECT name, sql FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
                request.tables
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ) as cursor:
                rows = await cursor.fetchall()

        table_info = []
        total_rows = 0

        for row in rows:
            table_name = row['name']
            safe_table = table_name.replace('"', '""')
            
            if request.names_only:
                try:
                    async with db.execute(f'SELECT COUNT(*) as count FROM "{safe_table}"') as cursor:
                        count = (await cursor.fetchone())['count']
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
                async with db.execute(f'SELECT COUNT(*) as count FROM "{safe_table}"') as cursor:
                    count = (await cursor.fetchone())['count']
                table_obj["row_count"] = count
                total_rows += count

                if request.include_schema:
                    schema = await get_table_schema(db, table_name)
                    table_obj["columns"] = schema

                if request.include_samples and count > 0:
                    async with db.execute(f'SELECT * FROM "{safe_table}" LIMIT {request.sample_size}') as cursor:
                        samples = await cursor.fetchall()
                    table_obj["sample_data"] = [
                        row_to_dict(r) for r in samples
                    ]

                table_info.append(table_obj)

            except Exception as e:
                logger.warning(f"Error on {table_name}: {e}")
                table_obj["error"] = str(e)
                table_info.append(table_obj)

        return {
            "success": True,
            "database": {
                "path": settings.db_path,
                "exists": os.path.exists(settings.db_path),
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
    db: aiosqlite.Connection = Depends(get_db),
    api_key: str = Depends(get_api_key)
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
    return await database_overview(req, db)

@app.get("/tables", tags=["Schema"], operation_id="list_tables", response_model=ListTablesResponse)
async def list_tables(db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)) -> ListTablesResponse:
    """List all database tables with row counts.
    
    Returns:
        ListTablesResponse: Object containing success flag, count, and array of tables with names and row counts.
    """
    req = DatabaseOverviewRequest(names_only=True)
    resp = await database_overview(req, db)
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
    db: aiosqlite.Connection = Depends(get_db),
    api_key: str = Depends(get_api_key)
):
    """GET variant of /table for easier integration.
    Example: /table/ACHANGE?sample_size=5&include_stats=false
    """
    req = ExploreTableRequest(
        table_name=table_name,
        sample_size=sample_size,
        include_stats=include_stats,
    )
    return await explore_table(req, db)

# --- Lightweight ping endpoint for connectivity checks ---
@app.get("/ping", include_in_schema=False)
async def ping():
    return {"pong": True, "timestamp": datetime.now().isoformat()}

@app.post("/convert-timestamp", tags=["Query"], operation_id="convert_timestamp")
async def convert_timestamp(timestamp: Union[int, float] = None, format_type: str = "core_data"):
    """
    Convert timestamps between different formats.
    
    Args:
        timestamp: The timestamp to convert
        format_type: 'core_data' (seconds since 2001-01-01) or 'unix' (seconds since 1970-01-01)
        
    Returns:
        Converted timestamp in human-readable format
    """
    try:
        if timestamp is None:
            raise HTTPException(status_code=400, detail="Timestamp parameter required")
        
        if format_type.lower() == "core_data":
            human_readable = convert_core_data_timestamp(timestamp)
            return {
                "success": True,
                "input_timestamp": timestamp,
                "input_format": "Core Data (seconds since 2001-01-01)",
                "output": human_readable,
                "output_format": "ISO 8601 Amsterdam time (UTC+1/UTC+2)"
            }
        elif format_type.lower() == "unix":
            dt_utc = datetime.fromtimestamp(timestamp, tz=ZoneInfo("UTC"))
            dt_amsterdam = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
            human_readable = dt_amsterdam.isoformat()
            return {
                "success": True,
                "input_timestamp": timestamp,
                "input_format": "Unix epoch (seconds since 1970-01-01)",
                "output": human_readable,
                "output_format": "ISO 8601 Amsterdam time (UTC+1/UTC+2)"
            }
        else:
            raise HTTPException(status_code=400, detail="Invalid format_type. Use 'core_data' or 'unix'")
            
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid timestamp: {str(e)}")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Conversion error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/features/apple_photos/assets", tags=["Features"], operation_id="get_apple_photos_assets")
async def get_apple_photos_assets(limit: int = 200, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """
    Get a joined view of Apple Photos assets with their origin information.
    This joins ZASSET with ZADDITIONALASSETATTRIBUTES to provide:
    - File Name
    - Uniform Type Identifier (UTI)
    - Added Date (Human Readable)
    - Origin (App Name or Bundle ID)
    
    Use this endpoint to correctly identify where photos came from (Camera, WhatsApp, Screenshots, etc.).
    """
    try:
        limit = validate_limit(limit)
        
        query = """
        SELECT 
            A.ZFILENAME,
            A.ZUNIFORMTYPEIDENTIFIER,
            A.ZADDEDDATE,
            ADDL.ZIMPORTEDBYDISPLAYNAME,
            ADDL.ZIMPORTEDBYBUNDLEIDENTIFIER
        FROM ZASSET A
        LEFT JOIN ZADDITIONALASSETATTRIBUTES ADDL ON A.ZADDITIONALATTRIBUTES = ADDL.Z_PK
        ORDER BY A.ZADDEDDATE
        LIMIT ?
        """
        
        async with db.execute(query, (limit,)) as cursor:
            rows = await cursor.fetchall()
        
        results = []
        for row in rows:
            row_dict = row_to_dict(row)
            
            # Process Origin
            origin_display = row_dict.get('ZIMPORTEDBYDISPLAYNAME')
            origin_bundle = row_dict.get('ZIMPORTEDBYBUNDLEIDENTIFIER')
            
            origin = "Unknown"
            if origin_display:
                origin = origin_display
            elif origin_bundle:
                origin = origin_bundle
            else:
                # Heuristic: If no import info, it's likely native camera
                origin = "Camera (Native)"
            
            if origin_bundle and origin_bundle != origin:
                origin += f" ({origin_bundle})"
            
            row_dict['calculated_origin'] = origin
            
            # Process Date
            added_timestamp = row_dict.get('ZADDEDDATE')
            if added_timestamp:
                row_dict['added_date_human'] = convert_core_data_timestamp(added_timestamp)
            
            results.append(row_dict)
            
        return {
            "success": True,
            "count": len(results),
            "results": results
        }
            
    except Exception as e:
        logger.error(f"Apple Photos Assets error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# --- Basic request logging middleware (only method & path) ---
@app.middleware("http")
async def log_requests(request, call_next):
    logger.info(f"➡ {request.method} {request.url.path} from UA={request.headers.get('user-agent','?')}")
    response = await call_next(request)
    logger.info(f"⬅ {request.method} {request.url.path} status={response.status_code}")
    return response

@app.post("/query-advanced", tags=["Query"], operation_id="query_advanced")
async def smart_query(request: SmartQueryRequest, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """Query with filters, search, dates, pagination"""
    try:
        if not await validate_table_exists(db, request.table_name):
            raise HTTPException(status_code=404, detail=f"Table not found: {request.table_name}")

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
            schema = await get_table_schema(db, request.table_name)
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

        async with db.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            results = [row_to_dict(row) for row in rows]

        total_count = None
        if request.include_total_count:
            count_query = f'SELECT COUNT(*) as total FROM "{safe_table}"'
            if conditions:
                count_query += " WHERE " + " AND ".join(conditions)
            async with db.execute(count_query, params) as cursor:
                total_count = (await cursor.fetchone())['total']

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
async def explore_table(request: ExploreTableRequest, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """Explore table schema and samples"""
    try:
        if not await validate_table_exists(db, request.table_name):
            raise HTTPException(status_code=404, detail=f"Table not found")

        safe_table = request.table_name.replace('"', '""')

        async with db.execute(f'SELECT COUNT(*) as total FROM "{safe_table}"') as cursor:
            total_rows = (await cursor.fetchone())['total']

        schema = await get_table_schema(db, request.table_name)

        async with db.execute(f'SELECT * FROM "{safe_table}" LIMIT {min(request.sample_size, 100)}') as cursor:
            rows = await cursor.fetchall()
            samples = [row_to_dict(row) for row in rows]

        stats = {}
        if request.include_stats and total_rows > 0:
            for col in schema:
                col_name = col['name']
                try:
                    async with db.execute(
                        f'SELECT COUNT(*) as nulls FROM "{safe_table}" WHERE "{col_name}" IS NULL'
                    ) as cursor:
                        null_count = (await cursor.fetchone())['nulls']

                    async with db.execute(
                        f'SELECT COUNT(DISTINCT "{col_name}") as uniques FROM "{safe_table}"'
                    ) as cursor:
                        unique_count = (await cursor.fetchone())['uniques']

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
