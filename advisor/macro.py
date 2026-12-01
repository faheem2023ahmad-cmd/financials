"""FRED series and release dates, with optional ALFRED as-of retrieval."""

import math
import os
from contextlib import closing
from datetime import date, timedelta
from functools import lru_cache

import httpx

from . import store
from .history import get_response

SERIES = ("VIXCLS", "FEDFUNDS", "DGS10", "DGS2", "CPIAUCSL", "UNRATE", "GDP", "DTWEXBGS")
MAJOR_RELEASES = {"Consumer Price Index", "Employment Situation", "Gross Domestic Product",
                  "Personal Income and Outlays", "Producer Price Index"}


def _pages(client, endpoint, field, params):
    offset = 0
    while True:
        data = get_response(client, f"https://api.stlouisfed.org/fred/{endpoint}",
                            {**params, "offset": offset, "limit": 1000, "file_type": "json",
                             "api_key": os.environ["FRED_API_KEY"]}).json()
        rows = data.get(field)
        if not isinstance(rows, list):
            raise ValueError("FRED returned an invalid response.")
        yield from rows
        offset += len(rows)
        if not rows or offset >= int(data.get("count", offset)):
            return


@lru_cache(maxsize=8)
def refresh(as_of, observation_start, current):
    if not os.getenv("FRED_API_KEY"):
        raise ValueError("FRED coverage needs FRED_API_KEY.")
    observations, releases, gaps = [], [], []
    with httpx.Client(timeout=10) as client:
        for series in SERIES:
            try:
                rows = _pages(client, "series/observations", "observations", {
                    "series_id": series, "realtime_start": as_of.isoformat(), "realtime_end": as_of.isoformat(),
                    "observation_start": observation_start.isoformat(),
                })
                for row in rows:
                    value = None if row["value"] == "." else float(row["value"])
                    if value is not None and not math.isfinite(value):
                        raise ValueError()
                    observations.append((series, date.fromisoformat(row["date"]), as_of,
                                         date.fromisoformat(row["realtime_start"]),
                                         date.fromisoformat(row["realtime_end"]), value))
            except (ValueError, KeyError, TypeError, AttributeError):
                gaps.append(f"FRED {series} observations unavailable")
        if current:
            try:
                rows = _pages(client, "releases/dates", "release_dates", {
                    "realtime_start": as_of.isoformat(), "realtime_end": (as_of + timedelta(days=90)).isoformat(),
                    "include_release_dates_with_no_data": "true",
                })
                releases = [(row["release_id"], date.fromisoformat(row["date"]), row["release_name"])
                            for row in rows if row["release_name"] in MAJOR_RELEASES]
            except (ValueError, KeyError, TypeError, AttributeError):
                gaps.append("FRED release calendar unavailable")
    with closing(store.connection()) as conn:
        cursor = conn.cursor()
        if observations:
            cursor.executemany(
                "MERGE dbo.MacroObservation WITH (HOLDLOCK) AS d "
                "USING (SELECT ? SeriesId, ? ObservationDate, ? VintageAsOf, ? RealtimeStart, ? RealtimeEnd, ? [Value]) AS s "
                "ON d.SeriesId=s.SeriesId AND d.ObservationDate=s.ObservationDate AND d.VintageAsOf=s.VintageAsOf "
                "WHEN MATCHED THEN UPDATE SET RealtimeStart=s.RealtimeStart, RealtimeEnd=s.RealtimeEnd, [Value]=s.[Value] "
                "WHEN NOT MATCHED THEN INSERT (SeriesId,ObservationDate,VintageAsOf,RealtimeStart,RealtimeEnd,[Value]) "
                "VALUES (s.SeriesId,s.ObservationDate,s.VintageAsOf,s.RealtimeStart,s.RealtimeEnd,s.[Value]);",
                observations,
            )
        if releases:
            cursor.executemany(
                "MERGE dbo.MacroRelease WITH (HOLDLOCK) AS d USING (SELECT ? ReleaseId, ? ReleaseDate, ? ReleaseName) AS s "
                "ON d.ReleaseId=s.ReleaseId AND d.ReleaseDate=s.ReleaseDate "
                "WHEN MATCHED THEN UPDATE SET ReleaseName=s.ReleaseName, RetrievedAtUtc=SYSUTCDATETIME() "
                "WHEN NOT MATCHED THEN INSERT (ReleaseId,ReleaseDate,ReleaseName) VALUES (s.ReleaseId,s.ReleaseDate,s.ReleaseName);",
                releases,
            )
        conn.commit()
    latest = {}
    for series, observed, vintage, first, last, value in observations:
        if value is not None and (series not in latest or observed.isoformat() > latest[series]["date"]):
            latest[series] = {"date": observed.isoformat(), "value": value, "vintage_as_of": vintage.isoformat(),
                              "realtime_start": first.isoformat(), "realtime_end": last.isoformat()}
    return {"latest": latest, "gaps": gaps, "releases": [
        {"date": day.isoformat(), "title": name, "source": "FRED"} for _, day, name in sorted(releases, key=lambda row: row[1])
    ]}
