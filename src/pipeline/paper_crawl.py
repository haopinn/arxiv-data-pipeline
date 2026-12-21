"""Fill the paper store month by month. It can stop anywhere: the next run skips the months that are done."""
import json
import sqlite3
import xml.etree.ElementTree as ET
import zlib
from datetime import date, timedelta

import requests

from src.data_fetcher.paper_sources import SOURCES
from src.storage.paper_store import PaperStore

FIRST_MONTH = date(2016, 12, 1)
SETTLING_TIME = timedelta(days=90)  # journals often reach OpenAlex weeks after their publication date


def months(first: date, today: date) -> list[tuple[date, date]]:
    """(first day, last day) of every month up to today, newest first."""
    result = []
    while first <= today:
        following = (first + timedelta(days=31)).replace(day=1)
        result.append((first, following - timedelta(days=1)))
        first = following
    return result[::-1]


def crawl(store: PaperStore, state: sqlite3.Connection, today: date, sources=SOURCES):
    failures, totals = [], {name: {"found": 0, "new": 0} for name in sources}
    for name, (fetch, query) in sources.items():
        source = f"{name} {zlib.crc32(query.encode()):08x}"  # editing a query crawls its whole history again
        done = {row[0] for row in state.execute("SELECT month FROM crawled WHERE source = ?", (source,))}
        for start, end in months(FIRST_MONTH, today):
            if f"{start:%Y-%m}" in done:
                continue
            try:
                papers = fetch(query, start, end)
            except (requests.RequestException, ET.ParseError, RuntimeError) as error:
                failures.append(f"{name} {start:%Y-%m}: {error}")
                break  # leave this source alone until the next run, the others go on
            new = store.add(papers)
            print(f"{name} {start:%Y-%m}: {len(papers)} found, {new} new", flush=True)
            totals[name]["found"] += len(papers)
            totals[name]["new"] += new
            if end + SETTLING_TIME <= today:
                with state:
                    state.execute("INSERT INTO crawled VALUES (?, ?)", (source, f"{start:%Y-%m}"))
    # One line for the host's crawler monitor, which reads it from journald.
    print(json.dumps({"event": "crawler_run", "new": sum(row["new"] for row in totals.values()), "sources": totals}), flush=True)
    if failures:
        raise SystemExit("Crawl incomplete, " + "; ".join(failures))
