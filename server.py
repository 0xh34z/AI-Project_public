"""
Pure OpenAPI SQLite Database Tool Server
=========================================

This is a direct REST API version (NOT MCP, NOT mcpo).
Works natively with OpenWebUI without any bridges.

Run with:
  uvicorn server:app --host 0.0.0.0 --port 8001 --reload

Access interactive docs at: http://localhost:8001/docs
"""

import sqlite3
import json
import os
import logging
import secrets
from typing import List, Dict, Any, Optional, Union, Tuple
from contextlib import asynccontextmanager
from functools import lru_cache
import base64
from enum import Enum
from datetime import datetime
import re
from pathlib import Path
from zoneinfo import ZoneInfo
import asyncio

import aiosqlite

from fastapi import FastAPI, HTTPException, Depends, Security, status, File, UploadFile, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import httpx

from config import settings, DB_DIR
from auth import get_api_key
from db_manager import router as db_manager_router
from media_service import query_media_with_location, get_location_summary

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Platform enum for timestamp conversions
class TimestampPlatform(str, Enum):
    IOS = "ios"
    ANDROID = "android"
    UNIX_SECONDS = "unix_seconds"
    UNIX_MILLISECONDS = "unix_milliseconds"

# Database Dependency
async def get_db():
    async with aiosqlite.connect(settings.db_path) as db:
        db.row_factory = aiosqlite.Row
        yield db

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("=" * 70)
    logger.info("Starting Pure OpenAPI SQLite Tool Server")
    
    # Check if database file exists
    db_exists = Path(settings.db_path).exists()
    if db_exists:
        logger.info(f"Database: {settings.db_path}")
    else:
        logger.warning(f"No database found at: {settings.db_path}")
        # Use localhost for the message (more user-friendly)
        logger.info(f"Upload databases via: http://localhost:{settings.port}/manager")
    
    if not settings.api_key:
        generated_key = secrets.token_urlsafe(32)
        settings.api_key = generated_key
        logger.warning(f"NO API KEY SET! Generated temporary key: {generated_key}")
        logger.warning("Please set API_KEY in environment variables for persistence.")
    else:
        logger.info("API Key authentication enabled")

    # Create a shared HTTP client for all reverse‑geocoding calls
    app.state.http_client = httpx.AsyncClient(timeout=httpx.Timeout(settings.http_timeout))
        
    logger.info(f"Interactive docs: http://localhost:{settings.port}/docs")
    logger.info("=" * 70)
    try:
        yield
    finally:
        # Ensure the shared client is cleanly closed on shutdown
        client = getattr(app.state, "http_client", None)
        if client is not None:
            await client.aclose()
        logger.info("Shutting down...")

app = FastAPI(
    title="SQLite DB Tools",
    description="""Query SQLite databases via REST API. Supports iOS and Android databases with automatic timestamp conversions.
    
    **RECOMMENDED WORKFLOW:**
    1. Use /tables to list all tables in the database
    2. Use /table/{table_name} to explore a specific table's structure and sample data
    3. Use /query to execute custom SQL queries with automatic timestamp conversion
    
    **Platform Support:** Works with iOS (Core Data timestamps) and Android (Unix milliseconds) databases automatically.""",
    version="1.1.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url=None,
    openapi_tags=[
        {"name": "Query", "description": "Execute SQL queries - USE THIS for custom queries on any database"},
        {"name": "Schema", "description": "Explore database structure - START HERE to discover tables"},
        {"name": "Features", "description": "iOS Apple Photos ONLY - DO NOT use for Android databases"}
    ]
)

app.include_router(db_manager_router)
app.mount(
    "/static",
    StaticFiles(directory=str(Path(__file__).resolve().parent / "static")),
    name="static",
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
    convert_timestamps: Optional[List[str]] = Field(None, description="Columns with timestamps to convert (auto-detects iOS Core Data or Android Unix milliseconds)")
    timestamp_platform: Optional[TimestampPlatform] = Field(None, description="Force specific timestamp platform (auto-detects if not specified)")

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

class MediaLocationQueryRequest(BaseModel):
    country: Optional[str] = Field(None, description="Filter by country name or country code (e.g., 'Netherlands' or 'NL')")
    city: Optional[str] = Field(None, description="Filter by city name")
    limit: int = Field(100, description="Number of results", le=1000)
    offset: int = Field(0, description="Result offset for pagination")

# Response Models
class TableInfo(BaseModel):
    name: str
    # Make row_count optional with a default so tables that only have an error
    # (and therefore no row_count) don't cause validation errors.
    row_count: Optional[int] = 0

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


async def _get_table_counts(
    db: aiosqlite.Connection, table_names: List[str]
) -> Dict[str, int]:
    """
    Retrieve row counts for all provided tables, in parallel.

    Returns a mapping {table_name: row_count}. Tables that fail to count
    will be logged and omitted from the mapping.
    """

    async def _count_single(table: str) -> Tuple[str, Optional[int]]:
        safe_table = table.replace('"', '""')
        try:
            async with db.execute(
                f'SELECT COUNT(*) as count FROM "{safe_table}"'
            ) as cursor:
                row = await cursor.fetchone()
                return table, row["count"] if row is not None else 0
        except Exception as e:
            logger.warning(f"Row count failed for table {table}: {e}")
            return table, None

    tasks = [_count_single(name) for name in table_names]
    results = await asyncio.gather(*tasks, return_exceptions=False)

    counts: Dict[str, int] = {}
    for table, count in results:
        if count is not None:
            counts[table] = count
    return counts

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
    except Exception as e:
        logger.warning(f"Failed to validate existence of table {table_name}: {e}")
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

def convert_android_timestamp(timestamp: Union[int, float]) -> str:
    """
    Convert Android timestamp (Unix milliseconds) to human-readable date in Amsterdam timezone.
    Android typically stores timestamps as milliseconds since Unix epoch (1970-01-01).
    Automatically handles winter (UTC+1) and summer (UTC+2) time.
    
    Args:
        timestamp: Unix timestamp in milliseconds (can be int or float)
        
    Returns:
        ISO format datetime string in Amsterdam timezone
    """
    if isinstance(timestamp, (int, float)):
        # Convert milliseconds to seconds
        unix_timestamp = timestamp / 1000.0
        # Convert to Amsterdam timezone (handles DST automatically)
        dt_utc = datetime.fromtimestamp(unix_timestamp, tz=ZoneInfo("UTC"))
        dt_amsterdam = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
        return dt_amsterdam.isoformat()
    return str(timestamp)

def convert_timestamp_by_platform(timestamp: Union[int, float], platform: TimestampPlatform) -> str:
    """
    Convert timestamps based on the platform.
    
    Args:
        timestamp: The timestamp to convert
        platform: The platform format (ios, android, unix_seconds, unix_milliseconds)
        
    Returns:
        ISO format datetime string in Amsterdam timezone
    """
    if platform == TimestampPlatform.IOS:
        return convert_core_data_timestamp(timestamp)
    elif platform in [TimestampPlatform.ANDROID, TimestampPlatform.UNIX_MILLISECONDS]:
        return convert_android_timestamp(timestamp)
    elif platform == TimestampPlatform.UNIX_SECONDS:
        if isinstance(timestamp, (int, float)):
            dt_utc = datetime.fromtimestamp(timestamp, tz=ZoneInfo("UTC"))
            dt_amsterdam = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
            return dt_amsterdam.isoformat()
    return str(timestamp)

def auto_detect_and_convert_timestamp(timestamp: Union[int, float], db_path: str = None) -> str:
    """
    Automatically detect timestamp format and convert to human-readable date.
    Handles iOS Core Data, Android Unix milliseconds, and Unix seconds.
    
    Args:
        timestamp: The timestamp to convert
        db_path: Optional database path to help with detection
        
    Returns:
        ISO format datetime string in Amsterdam timezone
    """
    if not isinstance(timestamp, (int, float)):
        return str(timestamp)
    
    # Check if path indicates Android or iOS
    platform_hint = None
    if db_path:
        path_lower = str(db_path).lower().replace("\\", "/")
        if "/android/" in path_lower:
            platform_hint = "android"
        elif "/ios/" in path_lower or "photos.sqlite" in path_lower:
            platform_hint = "ios"
    
    # Unix milliseconds (Android) - typically 13 digits
    if timestamp > 1000000000000:  # > year 2001 in milliseconds
        return convert_android_timestamp(timestamp)
    
    # Core Data timestamps (iOS) - typically between -978307200 and 978307200 for reasonable dates
    # Or small positive numbers for dates after 2001
    elif platform_hint == "ios" or (0 <= timestamp <= 978307200):
        return convert_core_data_timestamp(timestamp)
    
    # Unix seconds - typically 10 digits
    elif timestamp > 1000000000:  # > year 2001 in seconds
        if isinstance(timestamp, (int, float)):
            dt_utc = datetime.fromtimestamp(timestamp, tz=ZoneInfo("UTC"))
            dt_amsterdam = dt_utc.astimezone(ZoneInfo("Europe/Amsterdam"))
            return dt_amsterdam.isoformat()
    
    # Default to Core Data if we can't determine
    return convert_core_data_timestamp(timestamp)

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
        "version": "1.1.0",
        "docs": "/docs",
        "current_database": settings.db_path,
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

@app.get("/diagnostics", tags=["Schema"], operation_id="diagnostics")
async def diagnostics(api_key: str = Depends(get_api_key)):
    """Get system diagnostics and configuration info"""
    db_path = Path(settings.db_path)
    
    diagnostics_info = {
        "status": "ok",
        "version": "1.1.0",
        "configuration": {
            "http_timeout": f"{settings.http_timeout}s",
            "query_timeout": f"{settings.query_timeout}s",
            "max_limit": settings.max_limit,
            "default_limit": settings.default_limit
        },
        "database": {
            "path": str(settings.db_path),
            "exists": db_path.exists(),
            "size_mb": round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0,
            "readable": os.access(settings.db_path, os.R_OK) if db_path.exists() else False
        },
        "recommendations": []
    }
    
    # Add recommendations based on configuration
    if settings.query_timeout < 60:
        diagnostics_info["recommendations"].append(
            "Consider increasing QUERY_TIMEOUT in .env for large databases (current: {}s)".format(settings.query_timeout)
        )
    
    if diagnostics_info["database"]["size_mb"] > 100 and settings.default_limit > 100:
        diagnostics_info["recommendations"].append(
            "Large database detected ({}MB). Consider using smaller LIMIT values to avoid timeouts".format(
                diagnostics_info["database"]["size_mb"]
            )
        )
    
    return diagnostics_info

@app.post("/query", tags=["Query"], operation_id="query")
async def query_database(request: QueryRequest, db: aiosqlite.Connection = Depends(get_db), api_key: str = Depends(get_api_key)):
    """Execute custom SQL SELECT queries on ANY database (iOS, Android, or other).
    
    **USE THIS ENDPOINT FOR:**
    - Querying any table in the current database
    - Finding latest/oldest records (use ORDER BY with LIMIT)
    - Filtering data (use WHERE clauses)
    - Joining tables
    - Android databases (notifications, photos, messages, etc.)
    
    **EXAMPLES:**
    - Latest record: SELECT * FROM table_name ORDER BY timestamp DESC LIMIT 1
    - Filter by date: SELECT * FROM table_name WHERE date > '2024-01-01'
    - Search text: SELECT * FROM table_name WHERE message LIKE '%search%'
    
    **TIMESTAMP CONVERSION:**
    Add "convert_timestamps": ["column_name"] to automatically convert timestamps to human-readable dates.
    Automatically detects iOS Core Data timestamps vs Android Unix milliseconds.
    """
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

                # Execute query with timeout protection and light streaming
                params = params_list[idx] if idx < len(params_list) else []
                async with db.execute(query, params) as cursor:
                    columns_meta = cursor.description
                    results: List[Dict[str, Any]] = []
                    try:
                        async for row in asyncio.wait_for(cursor, timeout=settings.query_timeout):
                            results.append(row_to_dict(row))
                            if len(results) >= max_results:
                                break
                    except asyncio.TimeoutError as e:
                        raise asyncio.TimeoutError(
                            f"Query {idx+1} exceeded timeout of {settings.query_timeout}s"
                        ) from e
                
                # Convert timestamps if requested (auto-detects platform)
                if request.convert_timestamps:
                    for result in results:
                        for col in request.convert_timestamps:
                            if col in result and result[col] is not None:
                                try:
                                    if request.timestamp_platform:
                                        # Use specified platform
                                        result[f"{col}_human_readable"] = convert_timestamp_by_platform(
                                            result[col], request.timestamp_platform
                                        )
                                    else:
                                        # Auto-detect platform
                                        result[f"{col}_human_readable"] = auto_detect_and_convert_timestamp(
                                            result[col], settings.db_path
                                        )
                                except Exception as e:
                                    logger.debug(f"Timestamp conversion failed for {col}: {e}")
                                    # Leave original value as‑is
                                    continue

                result_obj = {
                    "success": True,
                    "count": len(results),
                    "results": results
                }

                if request.include_schema and results:
                    result_obj["columns"] = [
                        {"name": desc[0], "type": "UNKNOWN"} for desc in columns_meta or []
                    ]

                results_list.append(result_obj)

            except Exception as e:
                logger.error(f"Query {idx+1} error: {e}")
                error_msg = str(e)
                
                # Provide helpful error messages for common issues
                if "timeout" in error_msg.lower() or isinstance(e, asyncio.TimeoutError):
                    error_msg = f"Query timeout after {settings.query_timeout}s. Try: 1) Add more specific WHERE clauses, 2) Reduce LIMIT, 3) Add indexes to the database, 4) Increase query_timeout in config"
                elif "no such table" in error_msg.lower():
                    error_msg = f"{error_msg}. Use /tables to list available tables"
                
                results_list.append({
                    "error": error_msg,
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
    """Get complete database overview - all tables, schemas, and optionally sample data.
    
    **USE /tables instead for a simpler list of tables.**
    This endpoint provides more detailed information including SQL CREATE statements.
    """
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

        table_info: List[Dict[str, Any]] = []
        total_rows = 0

        table_names = [row["name"] for row in rows]
        counts_by_table = await _get_table_counts(db, table_names)

        for row in rows:
            table_name = row["name"]
            safe_table = table_name.replace('"', '""')
            row_count = counts_by_table.get(table_name)

            if request.names_only:
                if row_count is not None:
                    table_info.append({"name": table_name, "row_count": row_count})
                    total_rows += row_count
                else:
                    table_info.append(
                        {
                            "name": table_name,
                            "error": "Failed to compute row count (see server logs)",
                        }
                    )
                continue
            
            table_obj: Dict[str, Any] = {
                "name": table_name,
                "sql": row["sql"],
            }

            try:
                if row_count is not None:
                    table_obj["row_count"] = row_count
                    total_rows += row_count

                if request.include_schema:
                    schema = await get_table_schema(db, table_name)
                    table_obj["columns"] = schema

                if request.include_samples and (row_count or 0) > 0:
                    async with db.execute(
                        f'SELECT * FROM "{safe_table}" LIMIT {request.sample_size}'
                    ) as cursor:
                        samples = await cursor.fetchall()
                    table_obj["sample_data"] = [row_to_dict(r) for r in samples]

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
    """**START HERE** - List all tables in the current database with row counts.
    
    **USE THIS FIRST** to discover what tables exist in the database before querying.
    Works with iOS, Android, and all other SQLite databases.
    
    Returns table names and row counts so you know which tables have data.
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
    """Explore a specific table's structure and sample data - USE THIS to understand table contents.
    
    **USE THIS AFTER /tables** to see:
    - Column names and types (schema)
    - Sample rows from the table
    - Statistics (null counts, unique values)
    
    Works with any database (iOS, Android, etc.).
    Example: /table/messages?sample_size=10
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
    """**iOS APPLE PHOTOS ONLY** - DO NOT use for Android databases!
    
    This endpoint ONLY works with iOS Photos.sqlite databases that have ZASSET and ZADDITIONALASSETATTRIBUTES tables.
    
    **FOR ANDROID DATABASES:** Use /tables to find the correct table names, then use /query with custom SQL.
    
    **This returns:**
    - File Name
    - Uniform Type Identifier (UTI)
    - Added Date (Human Readable)
    - Origin (Camera, WhatsApp, Screenshots, etc.)
    
    **ANDROID USERS:** Use /query with your specific table names (e.g., local_media, media, photos).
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
    """Advanced query builder with filters, search, and pagination.
    
    **USE /query INSTEAD** for most cases - it's simpler and more flexible.
    This endpoint is for structured queries with helper parameters (search_term, date ranges, etc.).
    """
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
            results: List[Dict[str, Any]] = []
            async for row in cursor:
                results.append(row_to_dict(row))
                if len(results) >= limit:
                    break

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
    """Explore a table's structure and sample data (POST version).
    
    **USE GET /table/{table_name} INSTEAD** - it's simpler.
    This POST version exists for compatibility but the GET version is recommended.
    """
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

        stats: Dict[str, Dict[str, int]] = {}
        if request.include_stats and total_rows > 0 and schema:
            # Compute null counts and unique value counts for all columns in a single query
            select_clauses = ["COUNT(*) as _total_rows"]
            for col in schema:
                col_name = col["name"]
                select_clauses.append(
                    f'COUNT(*) - COUNT("{col_name}") as "{col_name}__nulls"'
                )
                select_clauses.append(
                    f'COUNT(DISTINCT "{col_name}") as "{col_name}__uniques"'
                )

            stats_sql = f'SELECT {", ".join(select_clauses)} FROM "{safe_table}"'
            try:
                async with db.execute(stats_sql) as cursor:
                    row = await cursor.fetchone()
                if row is not None:
                    for col in schema:
                        col_name = col["name"]
                        null_key = f"{col_name}__nulls"
                        uniq_key = f"{col_name}__uniques"
                        # Use get with default 0 to be robust against unexpected column names
                        null_count = row[null_key] if null_key in row.keys() else 0
                        unique_count = row[uniq_key] if uniq_key in row.keys() else 0
                        stats[col_name] = {
                            "null_count": null_count,
                            "unique_values": unique_count,
                        }
            except Exception as e:
                logger.warning(f"Failed to compute statistics for table {request.table_name}: {e}")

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


# ============================================================================
# Location Endpoints
# ============================================================================

class ReverseGeocodeRequest(BaseModel):
    latitude: float = Field(..., description="Latitude coordinate")
    longitude: float = Field(..., description="Longitude coordinate")

class BatchReverseGeocodeRequest(BaseModel):
    locations: List[Dict[str, float]] = Field(..., description="List of {latitude, longitude} objects")

class LocationInfo(BaseModel):
    latitude: float
    longitude: float
    address: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    display_name: Optional[str] = None


# ============================================================================
# Location helpers & caches
# ============================================================================

# Cache for "which table has latitude/longitude" per database path
_location_table_cache: Dict[str, Tuple[Optional[str], bool]] = {}

# Simple in-memory cache for reverse geocode lookups
_reverse_geocode_cache: Dict[Tuple[float, float], Dict[str, Optional[str]]] = {}

# Limit concurrent requests to external geocoding API to be nice to the service
_GEOCODE_CONCURRENCY_LIMIT = 5


async def _detect_location_table(db: aiosqlite.Connection) -> Tuple[Optional[str], bool]:
    """
    Detect which table contains latitude/longitude columns and whether it's iOS-style.

    Returns:
        (table_name, is_ios)
    """
    db_path = Path(settings.db_path)
    # Include modification time in the cache key so switching/replacing databases
    # automatically invalidates cached table detection.
    try:
        mtime = db_path.stat().st_mtime if db_path.exists() else 0
    except OSError:
        mtime = 0
    cache_key = f"{db_path}:{mtime}"
    if cache_key in _location_table_cache:
        return _location_table_cache[cache_key]

    # Get all tables once
    async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cursor:
        tables = [row[0] for row in await cursor.fetchall()]

    table_with_location: Optional[str] = None
    is_ios = False

    # Strategy 1: Android-style tables with latitude/longitude columns
    for table in tables:
        try:
            async with db.execute(f"PRAGMA table_info({table})") as cursor:
                columns = [row[1] for row in await cursor.fetchall()]
            if "latitude" in columns and "longitude" in columns:
                async with db.execute(
                    f"SELECT COUNT(*) FROM {table} "
                    "WHERE latitude IS NOT NULL AND longitude IS NOT NULL"
                ) as cursor:
                    count = (await cursor.fetchone())[0]
                if count > 0:
                    table_with_location = table
                    break
        except Exception:
            continue

    # Strategy 2: iOS photo library tables
    if not table_with_location and "ZGENERICASSET" in tables:
        try:
            async with db.execute(
                """
                SELECT COUNT(*) FROM ZGENERICASSET
                WHERE ZLATITUDE IS NOT NULL AND ZLONGITUDE IS NOT NULL
                """
            ) as cursor:
                count = (await cursor.fetchone())[0]
            if count > 0:
                table_with_location = "ZGENERICASSET"
                is_ios = True
        except Exception:
            pass

    _location_table_cache[cache_key] = (table_with_location, is_ios)
    return table_with_location, is_ios

@app.post("/reverse-geocode", 
          tags=["Location"],
          summary="Get location details from coordinates",
          description="Convert latitude/longitude to human-readable address using OpenStreetMap Nominatim")
async def reverse_geocode(
    payload: ReverseGeocodeRequest,
    http_request: Request,
    api_key: str = Depends(get_api_key)
) -> LocationInfo:
    """
    Reverse geocode coordinates to get location information.
    Uses OpenStreetMap's Nominatim service (free, no API key required).
    """
    try:
        client: httpx.AsyncClient = http_request.app.state.http_client
        response = await client.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={
                "lat": payload.latitude,
                "lon": payload.longitude,
                "format": "json",
                "addressdetails": 1,
            },
            headers={"User-Agent": "SQLite-DB-Tools/1.0"},
        )

        if response.status_code != 200:
            raise HTTPException(status_code=response.status_code, detail="Geocoding service error")

        data = response.json()
        address_parts = data.get("address", {})

        return LocationInfo(
            latitude=payload.latitude,
            longitude=payload.longitude,
            display_name=data.get("display_name"),
            city=address_parts.get("city") or address_parts.get("town") or address_parts.get("village"),
            country=address_parts.get("country"),
            address=data.get("display_name"),
        )
    except httpx.RequestError as e:
        raise HTTPException(status_code=503, detail=f"Geocoding service unavailable: {str(e)}")
    except Exception as e:
        logger.error(f"Reverse geocode error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/reverse-geocode-batch",
          tags=["Location"],
          summary="Batch reverse geocode multiple coordinates",
          description="Convert multiple lat/lon pairs to addresses in a single request (much faster)")
async def reverse_geocode_batch(
    payload: BatchReverseGeocodeRequest,
    http_request: Request,
    api_key: str = Depends(get_api_key)
) -> Dict[str, Any]:
    """
    Reverse geocode multiple coordinates in parallel.
    Much faster than individual calls for getting city/country for multiple photos.
    Respects a small concurrency limit to play nicely with the Nominatim service.
    """
    try:
        client: httpx.AsyncClient = http_request.app.state.http_client
        sem = asyncio.Semaphore(_GEOCODE_CONCURRENCY_LIMIT)

        async def fetch_one(location: Dict[str, Any]) -> Dict[str, Any]:
            lat = location.get("latitude")
            lon = location.get("longitude")
            result: Dict[str, Any] = {
                "latitude": lat,
                "longitude": lon,
                "city": None,
                "country": None,
                "display_name": None,
            }
            async with sem:
                try:
                    response = await client.get(
                        "https://nominatim.openstreetmap.org/reverse",
                        params={
                            "lat": lat,
                            "lon": lon,
                            "format": "json",
                            "addressdetails": 1,
                        },
                        headers={"User-Agent": "SQLite-DB-Tools/1.0"},
                    )
                    if response.status_code == 200:
                        data = response.json()
                        address = data.get("address", {})
                        result["display_name"] = data.get("display_name")
                        result["city"] = address.get("city") or address.get("town") or address.get("village")
                        result["country"] = address.get("country")
                except Exception:
                    # Best effort: leave partially filled on errors
                    pass
            return result

        results = await asyncio.gather(*(fetch_one(loc) for loc in payload.locations))

        return {
            "success": True,
            "total": len(results),
            "results": list(results),
        }
        
    except Exception as e:
        logger.error(f"Batch reverse geocode error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/photo-locations",
         tags=["Location"], 
         summary="List all unique photo locations",
         description="Get all unique GPS coordinates from photos with location data. Works with Android and iOS photo libraries.")
async def get_photo_locations(
    limit: int = Query(100, description="Maximum number of unique locations to return"),
    api_key: str = Depends(get_api_key),
    db: aiosqlite.Connection = Depends(get_db)
) -> Dict[str, Any]:
    """
    Returns all unique GPS coordinates where photos were taken.
    Includes count of photos at each location.
    Works with both Android (unified_media, local_media) and iOS (photos.sqlite) databases.
    """
    try:
        # Detect the appropriate location table once (cached per database)
        table_with_location, is_ios = await _detect_location_table(db)

        if not table_with_location:
            return {
                "success": True,
                "total_locations": 0,
                "locations": [],
                "message": "No location data found in database",
                "available_tables": []
            }
        
        # Build query based on database type
        if is_ios:
            # iOS Apple Photos library
            location_query = f"""
                SELECT 
                    ZLATITUDE, ZLONGITUDE,
                    COUNT(*) as photo_count,
                    GROUP_CONCAT(ZFILENAME, ', ') as sample_files
                FROM {table_with_location}
                WHERE ZLATITUDE IS NOT NULL AND ZLONGITUDE IS NOT NULL
                GROUP BY ZLATITUDE, ZLONGITUDE
                ORDER BY photo_count DESC
                LIMIT ?
            """
        else:
            # Android or generic database
            async with db.execute(f"PRAGMA table_info({table_with_location})") as cursor:
                columns = [row[1] for row in await cursor.fetchall()]
            
            filename_col = 'filename' if 'filename' in columns else ('name' if 'name' in columns else None)
            
            if filename_col:
                location_query = f"""
                    SELECT 
                        latitude, longitude,
                        COUNT(*) as photo_count,
                        GROUP_CONCAT({filename_col}, ', ') as sample_files
                    FROM {table_with_location}
                    WHERE latitude IS NOT NULL AND longitude IS NOT NULL
                    GROUP BY latitude, longitude
                    ORDER BY photo_count DESC
                    LIMIT ?
                """
            else:
                location_query = f"""
                    SELECT 
                        latitude, longitude,
                        COUNT(*) as photo_count,
                        NULL as sample_files
                    FROM {table_with_location}
                    WHERE latitude IS NOT NULL AND longitude IS NOT NULL
                    GROUP BY latitude, longitude
                    ORDER BY photo_count DESC
                    LIMIT ?
                """
        
        async with db.execute(location_query, (limit,)) as cursor:
            rows = await cursor.fetchall()
        
        locations = []
        for row in rows:
            sample_files = row[3].split(', ')[:5] if row[3] else []
            locations.append({
                "latitude": row[0],
                "longitude": row[1],
                "photo_count": row[2],
                "sample_files": sample_files
            })
        
        return {
            "success": True,
            "total_locations": len(locations),
            "locations": locations,
            "table_used": table_with_location,
            "database_type": "iOS" if is_ios else "Android"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Photo locations error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/photos-with-location",
         tags=["Location"],
         summary="Get all photos with GPS coordinates",
         description="Returns photos that have location data with their coordinates. Works with Android and iOS photo libraries.")
async def get_photos_with_location(
    limit: int = Query(1000, description="Maximum number of photos to return"),
    api_key: str = Depends(get_api_key),
    db: aiosqlite.Connection = Depends(get_db)
) -> Dict[str, Any]:
    """
    Returns all photos that have GPS coordinates.
    Works with both Android and iOS photo libraries.
    """
    try:
        # Detect the appropriate location table once (cached per database)
        table_with_location, is_ios = await _detect_location_table(db)

        if not table_with_location:
            return {
                "success": True,
                "total_photos": 0,
                "photos": [],
                "message": "No location data found in database",
                "available_tables": []
            }
        
        # Build query based on database type
        if is_ios:
            # iOS Apple Photos - extract from Core Location data
            photo_query = f"""
                SELECT 
                    COALESCE(ZFILENAME, ZUNIFORMTYPEIDENTIFIER, 'photo') as filename,
                    COALESCE(ZFOLDERRELATIVEPATH, ZORIGINALFILENAME, '') as filepath,
                    ZLATITUDE, ZLONGITUDE,
                    ZDATECREATED as capture_timestamp,
                    ZUNIFORMTYPEIDENTIFIER as mime_type
                FROM {table_with_location}
                WHERE ZLATITUDE IS NOT NULL AND ZLONGITUDE IS NOT NULL
                ORDER BY ZDATECREATED DESC
                LIMIT ?
            """
        else:
            # Android or generic database - build dynamically
            async with db.execute(f"PRAGMA table_info({table_with_location})") as cursor:
                columns = {row[1] for row in await cursor.fetchall()}
            
            # Build SELECT clause dynamically
            select_parts: List[str] = []
            col_map: Dict[str, int] = {}
            
            if 'filename' in columns:
                select_parts.append('filename')
                col_map['filename'] = len(select_parts) - 1
            elif 'name' in columns:
                select_parts.append('name as filename')
                col_map['filename'] = len(select_parts) - 1
            else:
                select_parts.append('NULL as filename')
                col_map['filename'] = len(select_parts) - 1
            
            if 'filepath' in columns:
                select_parts.append('filepath')
                col_map['filepath'] = len(select_parts) - 1
            elif 'remote_url' in columns:
                select_parts.append('remote_url as filepath')
                col_map['filepath'] = len(select_parts) - 1
            elif 'content_uri' in columns:
                select_parts.append('content_uri as filepath')
                col_map['filepath'] = len(select_parts) - 1
            else:
                select_parts.append('NULL as filepath')
                col_map['filepath'] = len(select_parts) - 1
            
            select_parts.extend(['latitude', 'longitude'])
            col_map['latitude'] = len(select_parts) - 2
            col_map['longitude'] = len(select_parts) - 1
            
            if 'capture_timestamp' in columns:
                select_parts.append('capture_timestamp')
                col_map['timestamp'] = len(select_parts) - 1
            else:
                select_parts.append('NULL as capture_timestamp')
                col_map['timestamp'] = len(select_parts) - 1
            
            if 'mime_type' in columns:
                select_parts.append('mime_type')
                col_map['mime_type'] = len(select_parts) - 1
            else:
                select_parts.append('NULL as mime_type')
                col_map['mime_type'] = len(select_parts) - 1
            
            photo_query = f"""
                SELECT {', '.join(select_parts)}
                FROM {table_with_location}
                WHERE latitude IS NOT NULL AND longitude IS NOT NULL
                ORDER BY {select_parts[col_map['timestamp']]} DESC
                LIMIT ?
            """
        
        async with db.execute(photo_query, (limit,)) as cursor:
            rows = await cursor.fetchall()
        
        photos = []
        for idx, row in enumerate(rows):
            if is_ios:
                # iOS columns: filename, filepath, latitude, longitude, timestamp, mime_type
                filename = row[0]
                filepath = row[1]
                latitude = row[2]
                longitude = row[3]
                timestamp = row[4]
                mime_type = row[5]
            else:
                # Android columns (dynamic mapping)
                filename = row[col_map['filename']]
                filepath = row[col_map['filepath']]
                latitude = row[col_map['latitude']]
                longitude = row[col_map['longitude']]
                timestamp = row[col_map['timestamp']]
                mime_type = row[col_map['mime_type']]
            
            # Convert timestamp if needed
            if timestamp:
                if is_ios:
                    # iOS uses seconds since 2001-01-01 (Core Data timestamp)
                    if timestamp < 1000000000:  # Looks like iOS timestamp
                        # Convert from 2001 epoch to Unix epoch
                        timestamp = timestamp + 978307200
                elif timestamp > 10000000000:  # Likely milliseconds
                    timestamp = timestamp / 1000
            
            dt_str = None
            if timestamp:
                try:
                    dt = datetime.fromtimestamp(timestamp, tz=ZoneInfo("Europe/Amsterdam"))
                    dt_str = dt.strftime("%Y-%m-%d %H:%M:%S")
                except:
                    pass
            
            photos.append({
                "filename": filename,
                "filepath": filepath,
                "latitude": latitude,
                "longitude": longitude,
                "capture_timestamp": timestamp,
                "capture_datetime": dt_str,
                "mime_type": mime_type
            })
        
        return {
            "success": True,
            "total_photos": len(photos),
            "photos": photos,
            "table_used": table_with_location,
            "database_type": "iOS" if is_ios else "Android"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Photos with location error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/photo-locations-summary",
         tags=["Location"],
         summary="Get photo locations with city/country details",
         description="Returns all unique photo locations with reverse-geocoded city/country. Single API call (much faster).")
async def get_photo_locations_summary(
    limit: int = Query(50, description="Maximum number of locations to return"),
    api_key: str = Depends(get_api_key),
    db: aiosqlite.Connection = Depends(get_db)
) -> Dict[str, Any]:
    """
    Complete location summary in one call.
    Returns unique photo locations with city/country names.
    Much faster than making separate reverse-geocode calls.
    """
    try:
        # Detect the appropriate location table once (cached per database)
        table_with_location, is_ios = await _detect_location_table(db)

        if not table_with_location:
            return {
                "success": True,
                "total_locations": 0,
                "locations": [],
                "message": "No location data found"
            }
        
        # Get locations (unique lat/lon with photo counts)
        if is_ios:
            location_query = f"""
                SELECT 
                    ZLATITUDE, ZLONGITUDE,
                    COUNT(*) as photo_count
                FROM {table_with_location}
                WHERE ZLATITUDE IS NOT NULL AND ZLONGITUDE IS NOT NULL
                GROUP BY ZLATITUDE, ZLONGITUDE
                ORDER BY photo_count DESC
                LIMIT ?
            """
        else:
            location_query = f"""
                SELECT 
                    latitude, longitude,
                    COUNT(*) as photo_count
                FROM {table_with_location}
                WHERE latitude IS NOT NULL AND longitude IS NOT NULL
                GROUP BY latitude, longitude
                ORDER BY photo_count DESC
                LIMIT ?
            """
        
        async with db.execute(location_query, (limit,)) as cursor:
            rows = await cursor.fetchall()

        # Deduplicate coordinates to reduce external API calls
        coords: List[Tuple[float, float, int]] = []
        unique_coords: List[Tuple[float, float]] = []
        seen_coord_keys: set[Tuple[float, float]] = set()

        for row in rows:
            lat, lon, count = row[0], row[1], row[2]
            coords.append((lat, lon, count))
            key = (float(lat), float(lon))
            if key not in seen_coord_keys:
                seen_coord_keys.add(key)
                unique_coords.append(key)

        # Fetch reverse geocode info with small concurrency limit and cache
        sem = asyncio.Semaphore(_GEOCODE_CONCURRENCY_LIMIT)

        async def fetch_one(lat: float, lon: float, client: httpx.AsyncClient) -> None:
            key = (lat, lon)
            if key in _reverse_geocode_cache:
                return
            async with sem:
                try:
                    response = await client.get(
                        "https://nominatim.openstreetmap.org/reverse",
                        params={
                            "lat": lat,
                            "lon": lon,
                            "format": "json",
                            "addressdetails": 1,
                            "zoom": 10,
                        },
                        headers={"User-Agent": "SQLite-DB-Tools/1.0"},
                    )
                    if response.status_code == 200:
                        data = response.json()
                        address = data.get("address", {})
                        _reverse_geocode_cache[key] = {
                            "display_name": data.get("display_name", "Unknown"),
                            "city": address.get("city")
                            or address.get("town")
                            or address.get("village"),
                            "country": address.get("country"),
                        }
                except Exception:
                    # On failure, cache a "no data" entry to avoid hammering the API
                    _reverse_geocode_cache.setdefault(
                        key, {"display_name": None, "city": None, "country": None}
                    )

        async with httpx.AsyncClient(timeout=httpx.Timeout(settings.http_timeout)) as client:
            await asyncio.gather(
                *(fetch_one(lat, lon, client) for lat, lon in unique_coords)
            )

        # Build final locations list using cached reverse geocode info
        locations = []
        for lat, lon, count in coords:
            key = (float(lat), float(lon))
            geo = _reverse_geocode_cache.get(
                key, {"display_name": None, "city": None, "country": None}
            )
            locations.append(
                {
                    "latitude": lat,
                    "longitude": lon,
                    "photo_count": count,
                    "city": geo.get("city"),
                    "country": geo.get("country"),
                    "display_name": geo.get("display_name"),
                }
            )
        
        return {
            "success": True,
            "total_locations": len(locations),
            "locations": locations,
            "database_type": "iOS" if is_ios else "Android",
            "note": "All locations geocoded in a single request for optimal performance"
        }
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Photo locations summary error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/media/query", tags=["Media"], operation_id="query_media_with_location")
async def query_media_endpoint(
    request: MediaLocationQueryRequest,
    db: aiosqlite.Connection = Depends(get_db),
    api_key: str = Depends(get_api_key)
):
    """
    Query media files with GPS coordinates and optional location filtering.
    
    Supports filtering by country and city through reverse geocoding.
    
    **Parameters:**
    - `country`: Filter by country name or country code (e.g., 'Netherlands', 'NL', 'Belgium')
    - `city`: Filter by city name (e.g., 'Goes', 'Brussels')
    - `limit`: Max results (default 100, max 1000)
    - `offset`: Pagination offset
    
    **Response includes:**
    - Media files with all metadata
    - Reverse geocoded location data (city, country, address)
    - Pagination info
    
    **Example requests:**
    - All media in Netherlands: `{"country": "Netherlands"}`
    - All photos in Brussels: `{"country": "Belgium", "city": "Brussels"}`
    - First 50 results: `{"limit": 50, "offset": 0}`
    """
    try:
        result = await query_media_with_location(
            db,
            country=request.country,
            city=request.city,
            limit=request.limit,
            offset=request.offset
        )
        return {
            "success": True,
            "data": result
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Media query error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/media/locations", tags=["Media"], operation_id="get_location_summary")
async def location_summary_endpoint(
    db: aiosqlite.Connection = Depends(get_db),
    api_key: str = Depends(get_api_key)
):
    """
    Get a summary of all media locations in the database.
    
    Returns:
    - Total number of unique locations
    - Breakdown by country and city
    - Media count per location
    
    **Example response:**
    ```json
    {
        "total_locations": 3,
        "countries": {
            "Netherlands": {
                "cities": {"Goes": 5, "Amsterdam": 2},
                "media_count": 7
            },
            "Belgium": {
                "cities": {"Brussels": 3},
                "media_count": 3
            }
        }
    }
    ```
    """
    try:
        result = await get_location_summary(db)
        return {
            "success": True,
            "data": result
        }
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Location summary error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
