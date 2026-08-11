"""
Media Service for querying media files with GPS coordinates and location data.

Handles:
- Querying media files from Android/iOS databases
- Reverse geocoding coordinates to addresses
- Filtering media by location (country, city, coordinates)
- Timestamp conversion and formatting
"""

import sqlite3
import logging
import aiosqlite
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
from functools import lru_cache

logger = logging.getLogger(__name__)

# Cache reverse geocoding to avoid repeated API calls
@lru_cache(maxsize=256)
def _reverse_geocode_cached(lat: float, lon: float, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
    """
    Reverse geocode coordinates using OpenStreetMap Nominatim API (free, no key required).
    Results are cached to minimize API calls.
    """
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "lat": lat,
                    "lon": lon,
                    "format": "json",
                    "zoom": 10  # City-level precision
                },
                headers={"User-Agent": "ai-project-media-service/1.0"}
            )
            response.raise_for_status()
            data = response.json()
            
            return {
                "lat": lat,
                "lon": lon,
                "address": data.get("address", {}),
                "display_name": data.get("display_name", "Unknown"),
                "city": data.get("address", {}).get("city") or data.get("address", {}).get("town"),
                "country": data.get("address", {}).get("country"),
                "country_code": data.get("address", {}).get("country_code", "").upper()
            }
    except Exception as e:
        logger.error(f"Reverse geocode failed for ({lat}, {lon}): {e}")
        return None


async def reverse_geocode_batch(coordinates: List[Tuple[float, float]]) -> Dict[str, Any]:
    """
    Batch reverse geocode multiple coordinates.
    
    Args:
        coordinates: List of (latitude, longitude) tuples
        
    Returns:
        Dict mapping coordinate tuples to geocoding results
    """
    results = {}
    for lat, lon in coordinates:
        result = _reverse_geocode_cached(lat, lon)
        results[(lat, lon)] = result
    return results


async def query_media_with_location(
    db: aiosqlite.Connection,
    country: Optional[str] = None,
    city: Optional[str] = None,
    limit: int = 100,
    offset: int = 0
) -> Dict[str, Any]:
    """
    Query media files from Android/iOS media databases with GPS coordinates.
    
    Supports filtering by country and city (requires reverse geocoding).
    
    Args:
        db: Database connection
        country: Filter by country name or code
        city: Filter by city name
        limit: Number of results to return
        offset: Result offset for pagination
        
    Returns:
        Dict with results, pagination info, and location data
    """
    
    # Get all tables to determine if this is Android or iOS
    async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cursor:
        tables = await cursor.fetchall()
        table_names = [row[0] for row in tables]
    
    # Detect if this is iOS (has ZASSET table) or Android
    is_ios = "ZASSET" in table_names
    
    if is_ios:
        # iOS Photos database - use ZASSET table with ZLATITUDE/ZLONGITUDE
        media_table = "ZASSET"
    else:
        # Android database - look for common table names
        possible_tables = [
            "gphotos_1__local_media",
            "gphotos_local_media",
            "media_store_extras",
            "media",
            "files"
        ]
        
        media_table = None
        for table in possible_tables:
            if table in table_names:
                media_table = table
                break
    
    if not media_table:
        raise ValueError(f"No supported media table found. Available: {table_names}")
    
    # Query media with GPS coordinates
    # iOS uses ZLATITUDE/ZLONGITUDE, Android uses latitude/longitude
    if is_ios:
        lat_col = "ZLATITUDE"
        lon_col = "ZLONGITUDE"
    else:
        lat_col = "latitude"
        lon_col = "longitude"
    
    query = f"""
        SELECT 
            *
        FROM {media_table}
        WHERE {lat_col} IS NOT NULL 
            AND {lon_col} IS NOT NULL
            AND {lat_col} != 0
            AND {lon_col} != 0
        LIMIT {limit} OFFSET {offset}
    """
    
    try:
        async with db.execute(query) as cursor:
            rows = await cursor.fetchall()
            
            if not rows:
                return {
                    "media": [],
                    "pagination": {"limit": limit, "offset": offset, "total": 0},
                    "locations": {}
                }
            
            # Convert rows to dicts
            columns = [desc[0] for desc in cursor.description]
            media_list = []
            coordinates = set()
            
            for row in rows:
                media_dict = dict(zip(columns, row))
                
                # Extract GPS data (iOS or Android columns)
                if is_ios:
                    lat = media_dict.get("ZLATITUDE")
                    lon = media_dict.get("ZLONGITUDE")
                else:
                    lat = media_dict.get("latitude") or media_dict.get("lat")
                    lon = media_dict.get("longitude") or media_dict.get("lon")
                
                if lat and lon:
                    coordinates.add((float(lat), float(lon)))
                    
                # Convert Unix timestamp to readable format if present
                # iOS timestamps are different column names than Android
                if is_ios:
                    ts_cols = ["ZDATECREATED", "ZMODIFICATIONDATE", "ZADDEDDATE"]
                else:
                    ts_cols = ["capture_timestamp", "utc_timestamp", "date_taken", "date_modified"]
                
                for ts_col in ts_cols:
                    if ts_col in media_dict and isinstance(media_dict[ts_col], (int, float)):
                        ts_val = media_dict[ts_col]
                        # iOS: seconds since 2001-01-01, Android: Unix epoch milliseconds
                        if is_ios and ts_val > 1000000:  # iOS epoch is 2001, so larger values
                            # iOS timestamps are relative to 2001-01-01
                            ios_epoch = datetime(2001, 1, 1, tzinfo=ZoneInfo("UTC"))
                            try:
                                dt = ios_epoch + __import__('datetime').timedelta(seconds=ts_val)
                                media_dict[f"{ts_col}_readable"] = dt.isoformat()
                            except:
                                pass
                        elif ts_val > 10**10:  # Milliseconds (Android)
                            ts_val = ts_val / 1000
                            try:
                                dt = datetime.fromtimestamp(ts_val, tz=ZoneInfo("UTC"))
                                media_dict[f"{ts_col}_readable"] = dt.isoformat()
                            except:
                                pass
                
                media_list.append(media_dict)
            
            # Reverse geocode all unique coordinates
            geocoding_results = await reverse_geocode_batch(list(coordinates))
            
            # Filter results if country/city specified
            filtered_media = media_list
            if country or city:
                filtered_media = []
                for media in media_list:
                    if is_ios:
                        lat = media.get("ZLATITUDE")
                        lon = media.get("ZLONGITUDE")
                    else:
                        lat = media.get("latitude") or media.get("lat")
                        lon = media.get("longitude") or media.get("lon")
                    
                    geo = geocoding_results.get((lat, lon))
                    
                    if not geo:
                        continue
                    
                    match = True
                    if country:
                        geo_country = geo.get("country_code", "").upper()
                        if geo_country != country.upper():
                            match = False
                    
                    if city and match:
                        geo_city = geo.get("city", "").lower()
                        if geo_city != city.lower():
                            match = False
                    
                    if match:
                        filtered_media.append(media)
            
            # Enrich media with location data
            for media in filtered_media:
                if is_ios:
                    lat = media.get("ZLATITUDE")
                    lon = media.get("ZLONGITUDE")
                else:
                    lat = media.get("latitude") or media.get("lat")
                    lon = media.get("longitude") or media.get("lon")
                
                geo = geocoding_results.get((lat, lon))
                
                if geo:
                    media["location"] = {
                        "city": geo.get("city"),
                        "country": geo.get("country"),
                        "country_code": geo.get("country_code"),
                        "address": geo.get("display_name"),
                        "coordinates": {
                            "latitude": lat,
                            "longitude": lon
                        }
                    }
            
            # Get total count
            count_query = f"""
                SELECT COUNT(*) as total
                FROM {media_table}
                WHERE {lat_col} IS NOT NULL 
                    AND {lon_col} IS NOT NULL
                    AND {lat_col} != 0
                    AND {lon_col} != 0
            """
            async with db.execute(count_query) as count_cursor:
                count_row = await count_cursor.fetchone()
                total = count_row[0] if count_row else 0
            
            # Convert tuple keys to strings for JSON serialization
            locations_serializable = {
                f"{lat},{lon}": data 
                for (lat, lon), data in geocoding_results.items()
            }
            
            return {
                "media": filtered_media,
                "pagination": {
                    "limit": limit,
                    "offset": offset,
                    "total": total,
                    "has_more": offset + len(filtered_media) < total
                },
                "locations": locations_serializable,
                "table_name": media_table
            }
    
    except Exception as e:
        logger.error(f"Media query failed: {e}")
        raise


async def get_location_summary(
    db: aiosqlite.Connection,
) -> Dict[str, Any]:
    """
    Get a summary of all media locations in the database.
    
    Returns:
        Dict with location statistics and country/city breakdown
    """
    
    # Get all tables to determine if this is Android or iOS
    async with db.execute("SELECT name FROM sqlite_master WHERE type='table'") as cursor:
        tables = await cursor.fetchall()
        table_names = [row[0] for row in tables]
    
    # Detect if this is iOS or Android
    is_ios = "ZASSET" in table_names
    
    if is_ios:
        media_table = "ZASSET"
        lat_col = "ZLATITUDE"
        lon_col = "ZLONGITUDE"
    else:
        # Android database - look for common table names
        possible_tables = [
            "gphotos_1__local_media",
            "gphotos_local_media",
            "media_store_extras",
            "media",
            "files"
        ]
        
        media_table = None
        for table in possible_tables:
            if table in table_names:
                media_table = table
                break
        
        if not media_table:
            raise ValueError(f"No supported media table found. Available: {table_names}")
        
        lat_col = "latitude"
        lon_col = "longitude"
    
    # Get distinct coordinates
    query = f"""
        SELECT DISTINCT {lat_col}, {lon_col}
        FROM {media_table}
        WHERE {lat_col} IS NOT NULL 
            AND {lon_col} IS NOT NULL
            AND {lat_col} != 0
            AND {lon_col} != 0
    """
    
    async with db.execute(query) as cursor:
        rows = await cursor.fetchall()
        
        if not rows:
            return {
                "total_locations": 0,
                "countries": {},
                "table_name": media_table
            }
        
        coordinates = [(row[0], row[1]) for row in rows]
        
        # Reverse geocode all
        geocoding_results = await reverse_geocode_batch(coordinates)
        
        # Aggregate by country and city
        location_summary = {}
        
        for (lat, lon), geo in geocoding_results.items():
            if not geo:
                continue
            
            country = geo.get("country", "Unknown")
            city = geo.get("city", "Unknown")
            
            if country not in location_summary:
                location_summary[country] = {"cities": {}, "media_count": 0}
            
            if city not in location_summary[country]["cities"]:
                location_summary[country]["cities"][city] = 0
            
            location_summary[country]["cities"][city] += 1
            location_summary[country]["media_count"] += 1
        
        return {
            "total_locations": len(coordinates),
            "countries": location_summary,
            "table_name": media_table
        }
