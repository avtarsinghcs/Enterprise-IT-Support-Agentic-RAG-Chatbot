"""Standalone Model Context Protocol (MCP) Server for Date & Time tools.

Run directly over stdio (compatible with Claude Desktop, Cursor, Antigravity, or app/services/mcp_client.py):
    python mcp_datetime_server.py
"""
from datetime import datetime, date
import json
from zoneinfo import ZoneInfo
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("datetime-mcp-server")

TZ_ALIASES = {
    "utc": "UTC",
    "gmt": "Europe/London",
    "uk": "Europe/London",
    "london": "Europe/London",
    "ist": "Asia/Kolkata",
    "india": "Asia/Kolkata",
    "kolkata": "Asia/Kolkata",
    "delhi": "Asia/Kolkata",
    "mumbai": "Asia/Kolkata",
    "est": "America/New_York",
    "edt": "America/New_York",
    "new york": "America/New_York",
    "nyc": "America/New_York",
    "cst": "America/Chicago",
    "chicago": "America/Chicago",
    "mst": "America/Denver",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "los angeles": "America/Los_Angeles",
    "california": "America/Los_Angeles",
    "sf": "America/Los_Angeles",
    "dubai": "Asia/Dubai",
    "uae": "Asia/Dubai",
    "singapore": "Asia/Singapore",
    "sgt": "Asia/Singapore",
    "tokyo": "Asia/Tokyo",
    "jst": "Asia/Tokyo",
    "japan": "Asia/Tokyo",
    "sydney": "Australia/Sydney",
    "berlin": "Europe/Berlin",
    "cet": "Europe/Berlin",
    "paris": "Europe/Paris",
}


def _resolve_tz(name: str) -> ZoneInfo:
    cleaned = (name or "UTC").strip()
    mapped = TZ_ALIASES.get(cleaned.lower(), cleaned)
    try:
        return ZoneInfo(mapped)
    except Exception:
        return ZoneInfo("UTC")


@mcp.tool()
def get_current_datetime(timezone_name: str = "UTC") -> str:
    """Get the current date, time, day of week, and ISO timestamp for a given timezone (e.g. UTC, IST, Asia/Kolkata, America/New_York)."""
    tz = _resolve_tz(timezone_name)
    now = datetime.now(tz)
    return json.dumps({
        "timezone": str(tz),
        "date": now.strftime("%Y-%m-%d"),
        "day_of_week": now.strftime("%A"),
        "time_12h": now.strftime("%I:%M:%S %p"),
        "time_24h": now.strftime("%H:%M:%S"),
        "utc_offset": now.strftime("%z"),
        "iso": now.isoformat(),
    })


@mcp.tool()
def convert_timezone(time_str: str, from_tz: str, to_tz: str) -> str:
    """Convert a time (HH:MM or YYYY-MM-DD HH:MM) from one timezone to another."""
    src = _resolve_tz(from_tz)
    dst = _resolve_tz(to_tz)
    cleaned = (time_str or "").strip()
    dt = None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%H:%M", "%I:%M %p"):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            if fmt in ("%H:%M", "%I:%M %p"):
                today = datetime.now(src)
                dt = today.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
            else:
                dt = parsed.replace(tzinfo=src)
            break
        except ValueError:
            continue
    if dt is None:
        return json.dumps({"error": f"Could not parse time '{time_str}'. Use 'HH:MM' or 'YYYY-MM-DD HH:MM'."})
    converted = dt.astimezone(dst)
    return json.dumps({
        "from_timezone": str(src),
        "from_time": dt.strftime("%Y-%m-%d %I:%M %p"),
        "to_timezone": str(dst),
        "to_time_12h": converted.strftime("%Y-%m-%d %I:%M %p"),
        "to_time_24h": converted.strftime("%Y-%m-%d %H:%M"),
        "day_of_week": converted.strftime("%A"),
    })


@mcp.tool()
def days_between_dates(start_date: str, end_date: str) -> str:
    """Calculate the exact number of days between two YYYY-MM-DD dates (pass 'today' for today's date)."""
    def _parse(val: str) -> date:
        v = (val or "").strip().lower()
        if v in ("", "today", "now"):
            return datetime.now(ZoneInfo("UTC")).date()
        return date.fromisoformat(v[:10])

    try:
        d1 = _parse(start_date)
        d2 = _parse(end_date)
        diff = (d2 - d1).days
        return json.dumps({
            "start_date": d1.isoformat(),
            "end_date": d2.isoformat(),
            "days_difference": diff,
            "absolute_days": abs(diff),
        })
    except Exception as exc:
        return json.dumps({"error": f"Invalid date format (use YYYY-MM-DD): {exc}"})


if __name__ == "__main__":
    mcp.run(transport="stdio")
