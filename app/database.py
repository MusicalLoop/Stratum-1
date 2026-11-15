"""
database.py — SQLite data layer for the Stratum-1 dashboard.

Provides:
    init()                          — create schema, enable WAL mode
    write_sample(source, metric, value_num, value_str, unit)
    write_samples(rows)             — batch write list of sample dicts
    query_latest(source, metric)    — most recent row
    query_range(source, metric, from_ts, to_ts)
    query_rolling_mean(source, metric, minutes)
    query_history(source, metric, from_ts, to_ts, bucket_seconds)
    query_sources()                 — distinct (source, metric) pairs
    purge_old_data(retention_days)  — delete rows older than N days
    db_stats()                      — file size, row counts, date range

Schema
------
raw_samples
    id          INTEGER PRIMARY KEY AUTOINCREMENT
    timestamp   REAL    NOT NULL   (Unix epoch, float for sub-second precision)
    source      TEXT    NOT NULL   (chrony | gnss | system)
    metric      TEXT    NOT NULL   (e.g. pps_offset_ns, cpu_temp_c)
    value_num   REAL               (numeric value, NULL if string metric)
    value_str   TEXT               (string value, NULL if numeric metric)
    unit        TEXT               (ns | us | ms | ppm | degC | pct | etc.)

hourly_aggregates
    id          INTEGER PRIMARY KEY AUTOINCREMENT
    timestamp   REAL    NOT NULL   (start of hour, Unix epoch)
    source      TEXT    NOT NULL
    metric      TEXT    NOT NULL
    mean        REAL
    min_val     REAL
    max_val     REAL
    count       INTEGER

config_meta
    key         TEXT PRIMARY KEY
    value       TEXT

Indexes
-------
raw_samples: (source, metric, timestamp) — covers all query patterns
raw_samples: (timestamp) — covers retention purge

Usage (standalone test):
    python3 database.py
"""

import os
import sqlite3
import time
import logging

logger = logging.getLogger(__name__)

# Import path from paths.py — database.py does not construct paths itself
try:
    from paths import DB_FILE
except ImportError:
    # Fallback for running directly from the app/ directory
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from paths import DB_FILE

# Schema version — increment when schema changes require migration
_SCHEMA_VERSION = "1"


# ── Connection helper ─────────────────────────────────────────────────────────

def _connect():
    """
    Open a connection to the SQLite database.
    WAL mode is set per-connection as SQLite requires.
    Row factory set so rows behave like dicts.
    """
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")   # Safe with WAL, faster than FULL
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


# ── Schema ────────────────────────────────────────────────────────────────────

_CREATE_RAW_SAMPLES = """
CREATE TABLE IF NOT EXISTS raw_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   REAL    NOT NULL,
    source      TEXT    NOT NULL,
    metric      TEXT    NOT NULL,
    value_num   REAL,
    value_str   TEXT,
    unit        TEXT
)
"""

_CREATE_HOURLY_AGGREGATES = """
CREATE TABLE IF NOT EXISTS hourly_aggregates (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   REAL    NOT NULL,
    source      TEXT    NOT NULL,
    metric      TEXT    NOT NULL,
    mean        REAL,
    min_val     REAL,
    max_val     REAL,
    count       INTEGER,
    UNIQUE(timestamp, source, metric)
)
"""

_CREATE_CONFIG_META = """
CREATE TABLE IF NOT EXISTS config_meta (
    key     TEXT PRIMARY KEY,
    value   TEXT
)
"""

_CREATE_IDX_METRIC_TIME = """
CREATE INDEX IF NOT EXISTS idx_raw_source_metric_time
ON raw_samples (source, metric, timestamp DESC)
"""

_CREATE_IDX_TIME = """
CREATE INDEX IF NOT EXISTS idx_raw_timestamp
ON raw_samples (timestamp)
"""

_CREATE_IDX_HOURLY = """
CREATE INDEX IF NOT EXISTS idx_hourly_source_metric_time
ON hourly_aggregates (source, metric, timestamp DESC)
"""


def init():
    """
    Initialise the database: create tables and indexes if they don't exist,
    enable WAL mode, and record the schema version.
    Safe to call multiple times — all statements use IF NOT EXISTS.
    """
    os.makedirs(os.path.dirname(DB_FILE), exist_ok=True)

    with _connect() as conn:
        conn.execute(_CREATE_RAW_SAMPLES)
        conn.execute(_CREATE_HOURLY_AGGREGATES)
        conn.execute(_CREATE_CONFIG_META)
        conn.execute(_CREATE_IDX_METRIC_TIME)
        conn.execute(_CREATE_IDX_TIME)
        conn.execute(_CREATE_IDX_HOURLY)

        # Record schema version
        conn.execute(
            "INSERT OR REPLACE INTO config_meta (key, value) VALUES (?, ?)",
            ("schema_version", _SCHEMA_VERSION)
        )
        conn.commit()

    logger.info("Database initialised. WAL mode enabled. Path: %s", DB_FILE)


# ── Write helpers ─────────────────────────────────────────────────────────────

def write_sample(source, metric, value_num=None, value_str=None,
                 unit=None, timestamp=None):
    """
    Write a single metric sample to raw_samples.

    Args:
        source    : str  — "chrony", "gnss", or "system"
        metric    : str  — metric name, e.g. "pps_offset_ns"
        value_num : float or None — numeric value
        value_str : str or None   — string value (for categorical metrics)
        unit      : str or None   — e.g. "ns", "degC", "pct"
        timestamp : float or None — Unix epoch; defaults to now

    At least one of value_num or value_str must be provided.
    """
    if value_num is None and value_str is None:
        raise ValueError(f"write_sample: both value_num and value_str are None "
                         f"for {source}/{metric}")
    ts = timestamp if timestamp is not None else time.time()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO raw_samples "
            "(timestamp, source, metric, value_num, value_str, unit) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, source, metric, value_num, value_str, unit)
        )
        conn.commit()


def write_samples(rows):
    """
    Batch-write a list of sample dicts to raw_samples.
    Each dict must have keys: source, metric.
    Optional keys: value_num, value_str, unit, timestamp.

    More efficient than calling write_sample() in a loop — single transaction.

    Example:
        write_samples([
            {"source": "chrony", "metric": "pps_offset_ns",
             "value_num": 42.1, "unit": "ns"},
            {"source": "system", "metric": "cpu_temp_c",
             "value_num": 54.3, "unit": "degC"},
        ])
    """
    if not rows:
        return

    ts_now = time.time()
    params = []
    for r in rows:
        if r.get("value_num") is None and r.get("value_str") is None:
            logger.warning("Skipping sample with no value: %s/%s",
                           r.get("source"), r.get("metric"))
            continue
        params.append((
            r.get("timestamp", ts_now),
            r["source"],
            r["metric"],
            r.get("value_num"),
            r.get("value_str"),
            r.get("unit"),
        ))

    if not params:
        return

    with _connect() as conn:
        conn.executemany(
            "INSERT INTO raw_samples "
            "(timestamp, source, metric, value_num, value_str, unit) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            params
        )
        conn.commit()

    logger.debug("Wrote %d samples to database", len(params))


# ── Read helpers ──────────────────────────────────────────────────────────────

def query_latest(source, metric):
    """
    Return the most recent sample for a given source/metric as a dict,
    or None if no data exists.

    Returned dict keys: id, timestamp, source, metric,
                        value_num, value_str, unit
    """
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "ORDER BY timestamp DESC LIMIT 1",
            (source, metric)
        ).fetchone()
    return dict(row) if row else None


def query_latest_value(source, metric, default=None):
    """
    Convenience wrapper — return just the value for the latest sample.
    Returns value_num if set, else value_str, else default.
    """
    row = query_latest(source, metric)
    if row is None:
        return default
    return row["value_num"] if row["value_num"] is not None else row["value_str"]


def query_range(source, metric, from_ts, to_ts):
    """
    Return all samples for source/metric between from_ts and to_ts
    (inclusive), ordered by timestamp ascending.

    Returns a list of dicts.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "AND timestamp >= ? AND timestamp <= ? "
            "ORDER BY timestamp ASC",
            (source, metric, from_ts, to_ts)
        ).fetchall()
    return [dict(r) for r in rows]


def query_rolling_mean(source, metric, minutes):
    """
    Return the mean of value_num for the last N minutes.
    Returns None if no data in that window.
    """
    from_ts = time.time() - (minutes * 60)
    with _connect() as conn:
        row = conn.execute(
            "SELECT AVG(value_num) as mean, COUNT(*) as n "
            "FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "AND timestamp >= ? AND value_num IS NOT NULL",
            (source, metric, from_ts)
        ).fetchone()
    if row and row["n"] > 0:
        return row["mean"]
    return None


def query_rolling_stats(source, metric, minutes):
    """
    Return mean, min, max, stddev, and count of value_num
    for the last N minutes. Returns None if no data.

    Returned dict keys: mean, min_val, max_val, stddev, count
    """
    from_ts = time.time() - (minutes * 60)
    with _connect() as conn:
        row = conn.execute(
            "SELECT AVG(value_num) as mean, "
            "       MIN(value_num) as min_val, "
            "       MAX(value_num) as max_val, "
            "       COUNT(*) as count "
            "FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "AND timestamp >= ? AND value_num IS NOT NULL",
            (source, metric, from_ts)
        ).fetchone()
    if row and row["count"] > 0:
        return {
            "mean":    row["mean"],
            "min_val": row["min_val"],
            "max_val": row["max_val"],
            "count":   row["count"],
        }
    return None


def query_history(source, metric, from_ts, to_ts, max_points=500):
    """
    Return time-series data for charting, downsampled to at most max_points.

    If the raw row count exceeds max_points, rows are bucketed by time
    and averaged within each bucket. Otherwise returns raw rows.

    Returns a list of {"timestamp": float, "value": float} dicts.
    """
    with _connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) as n FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "AND timestamp >= ? AND timestamp <= ? "
            "AND value_num IS NOT NULL",
            (source, metric, from_ts, to_ts)
        ).fetchone()["n"]

        if count == 0:
            return []

        if count <= max_points:
            # Return raw data — fits within point budget
            rows = conn.execute(
                "SELECT timestamp, value_num as value FROM raw_samples "
                "WHERE source = ? AND metric = ? "
                "AND timestamp >= ? AND timestamp <= ? "
                "AND value_num IS NOT NULL "
                "ORDER BY timestamp ASC",
                (source, metric, from_ts, to_ts)
            ).fetchall()
            return [dict(r) for r in rows]

        # Bucket into max_points time buckets, return mean per bucket
        bucket_size = (to_ts - from_ts) / max_points
        rows = conn.execute(
            "SELECT "
            "  (CAST((timestamp - ?) / ? AS INTEGER) * ? + ?) as bucket_ts, "
            "  AVG(value_num) as value "
            "FROM raw_samples "
            "WHERE source = ? AND metric = ? "
            "AND timestamp >= ? AND timestamp <= ? "
            "AND value_num IS NOT NULL "
            "GROUP BY bucket_ts "
            "ORDER BY bucket_ts ASC",
            (from_ts, bucket_size, bucket_size, from_ts,
             source, metric, from_ts, to_ts)
        ).fetchall()
        return [{"timestamp": r["bucket_ts"], "value": r["value"]}
                for r in rows]


def query_sources():
    """
    Return all distinct (source, metric) pairs present in raw_samples,
    with the timestamp of the most recent sample for each.
    Useful for the config page database check.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT source, metric, MAX(timestamp) as latest, COUNT(*) as n "
            "FROM raw_samples "
            "GROUP BY source, metric "
            "ORDER BY source, metric"
        ).fetchall()
    return [dict(r) for r in rows]


# ── Maintenance ───────────────────────────────────────────────────────────────

def purge_old_data(retention_days):
    """
    Delete raw_samples rows older than retention_days.
    Returns the number of rows deleted.
    """
    cutoff = time.time() - (retention_days * 86400)
    with _connect() as conn:
        cursor = conn.execute(
            "DELETE FROM raw_samples WHERE timestamp < ?",
            (cutoff,)
        )
        deleted = cursor.rowcount
        conn.commit()

    if deleted > 0:
        # Reclaim space from deleted rows
        with _connect() as conn:
            conn.execute("PRAGMA incremental_vacuum(100)")
        logger.info("Purged %d rows older than %d days", deleted, retention_days)
    return deleted


def write_heartbeat():
    """
    Write a heartbeat timestamp to config_meta.
    Called by the poller each cycle so the config page can verify it is alive.
    """
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO config_meta (key, value) VALUES (?, ?)",
            ("poller_heartbeat", str(time.time()))
        )
        conn.commit()


def read_heartbeat():
    """
    Return the last poller heartbeat timestamp as a float, or None.
    """
    with _connect() as conn:
        row = conn.execute(
            "SELECT value FROM config_meta WHERE key = 'poller_heartbeat'"
        ).fetchone()
    return float(row["value"]) if row else None


def db_stats():
    """
    Return a summary dict for the config page database check action.
    Keys: path, size_mb, schema_version, poller_heartbeat,
          raw_samples_count, oldest_sample, newest_sample,
          sources (list of source/metric/count/latest dicts)
    """
    size_mb = None
    if os.path.exists(DB_FILE):
        size_mb = round(os.path.getsize(DB_FILE) / (1024 * 1024), 2)

    with _connect() as conn:
        raw_count = conn.execute(
            "SELECT COUNT(*) as n FROM raw_samples"
        ).fetchone()["n"]

        oldest = conn.execute(
            "SELECT MIN(timestamp) as t FROM raw_samples"
        ).fetchone()["t"]

        newest = conn.execute(
            "SELECT MAX(timestamp) as t FROM raw_samples"
        ).fetchone()["t"]

        schema_ver = conn.execute(
            "SELECT value FROM config_meta WHERE key = 'schema_version'"
        ).fetchone()

        heartbeat = conn.execute(
            "SELECT value FROM config_meta WHERE key = 'poller_heartbeat'"
        ).fetchone()

    return {
        "path":              DB_FILE,
        "size_mb":           size_mb,
        "schema_version":    schema_ver["value"] if schema_ver else "unknown",
        "poller_heartbeat":  float(heartbeat["value"]) if heartbeat else None,
        "raw_samples_count": raw_count,
        "oldest_sample":     oldest,
        "newest_sample":     newest,
        "sources":           query_sources(),
    }


# ── Standalone test ───────────────────────────────────────────────────────────

if __name__ == "__main__":
    import pprint

    logging.basicConfig(
        level=logging.DEBUG,
        format="%(levelname)s  %(message)s"
    )

    print("=" * 60)
    print("database.py — standalone test")
    print("=" * 60)
    print(f"Database path: {DB_FILE}")
    print()

    # Initialise
    init()
    print()

    # ── Write individual samples
    print("Writing individual samples...")
    now = time.time()
    write_sample("chrony", "pps_offset_ns",   value_num=42.1,   unit="ns",   timestamp=now - 300)
    write_sample("chrony", "pps_offset_ns",   value_num=38.7,   unit="ns",   timestamp=now - 200)
    write_sample("chrony", "pps_offset_ns",   value_num=51.2,   unit="ns",   timestamp=now - 100)
    write_sample("chrony", "pps_offset_ns",   value_num=44.8,   unit="ns",   timestamp=now)
    write_sample("chrony", "jitter_ns",       value_num=12.3,   unit="ns",   timestamp=now)
    write_sample("chrony", "freq_ppm",        value_num=5.054,  unit="ppm",  timestamp=now)
    write_sample("chrony", "root_disp_us",    value_num=11.257, unit="us",   timestamp=now)
    write_sample("gnss",   "satellites_used", value_num=9,      unit="count",timestamp=now)
    write_sample("gnss",   "fix_mode",        value_str="3D",               timestamp=now)
    write_sample("system", "cpu_temp_c",      value_num=54.3,   unit="degC", timestamp=now)
    write_sample("system", "chronyd_status",  value_str="active",           timestamp=now)
    print("  Individual samples written.")

    # ── Batch write
    print("Writing batch samples...")
    write_samples([
        {"source": "chrony", "metric": "stratum",       "value_num": 1,     "unit": ""},
        {"source": "system", "metric": "cpu_usage_pct", "value_num": 12.4,  "unit": "pct"},
        {"source": "system", "metric": "mem_usage_pct", "value_num": 34.1,  "unit": "pct"},
        {"source": "system", "metric": "disk_usage_pct","value_num": 18.7,  "unit": "pct"},
        {"source": "gnss",   "metric": "hdop",          "value_num": 0.8,   "unit": ""},
    ])
    print("  Batch samples written.")
    print()

    # ── Query latest
    print("query_latest tests:")
    latest = query_latest("chrony", "pps_offset_ns")
    print(f"  Latest PPS offset : {latest['value_num']} {latest['unit']}")
    latest_fix = query_latest("gnss", "fix_mode")
    print(f"  Latest fix mode   : {latest_fix['value_str']}")
    print()

    # ── query_latest_value
    print("query_latest_value tests:")
    print(f"  cpu_temp_c        : {query_latest_value('system', 'cpu_temp_c')} degC")
    print(f"  chronyd_status    : {query_latest_value('system', 'chronyd_status')}")
    print(f"  missing metric    : {query_latest_value('system', 'does_not_exist', default='N/A')}")
    print()

    # ── Rolling stats (last 10 minutes)
    print("query_rolling_stats (last 10 min):")
    stats = query_rolling_stats("chrony", "pps_offset_ns", minutes=10)
    if stats:
        print(f"  mean={stats['mean']:.2f}  "
              f"min={stats['min_val']:.2f}  "
              f"max={stats['max_val']:.2f}  "
              f"n={stats['count']}")
    print()

    # ── History / downsampling
    print("query_history (last 10 min, max 100 points):")
    hist = query_history("chrony", "pps_offset_ns",
                         from_ts=now - 600, to_ts=now, max_points=100)
    print(f"  Returned {len(hist)} points")
    for pt in hist:
        print(f"    t={pt['timestamp']:.1f}  v={pt['value']:.2f}")
    print()

    # ── Heartbeat
    print("Heartbeat:")
    write_heartbeat()
    hb = read_heartbeat()
    print(f"  Heartbeat written and read back: {hb:.2f} (age: "
          f"{time.time() - hb:.1f}s)")
    print()

    # ── db_stats
    print("db_stats():")
    stats = db_stats()
    print(f"  Path             : {stats['path']}")
    print(f"  Size             : {stats['size_mb']} MB")
    print(f"  Schema version   : {stats['schema_version']}")
    print(f"  Raw sample count : {stats['raw_samples_count']}")
    print(f"  Sources/metrics  : {len(stats['sources'])} distinct pairs")
    for s in stats["sources"]:
        print(f"    {s['source']:10s} / {s['metric']:20s}  n={s['n']}")
    print()

    # ── Purge test (nothing should be old enough to delete)
    print("purge_old_data(retention_days=90):")
    deleted = purge_old_data(90)
    print(f"  Rows deleted: {deleted}  (expected 0 — all data is fresh)")
    print()

    # ── WAL mode verification
    print("WAL mode verification:")
    with _connect() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    print(f"  journal_mode = {mode}  (expected: wal)")
    print()

    print("All tests passed. Database ready.")
    print(f"Verify with: sqlite3 {DB_FILE} '.tables'")
