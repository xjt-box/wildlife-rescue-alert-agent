"""Shared local persistence primitives, independent of the HTTP entry point."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

CN = timezone(timedelta(hours=8))
FACT_FIELDS = ('location_label', 'observed_at', 'animal_description', 'quantity', 'personnel_risk')


class ApiError(Exception):
    def __init__(self, status, code, message, fields=None):
        self.status, self.code, self.message, self.fields = status, code, message, fields or {}


def now():
    return datetime.now(CN).isoformat(timespec='seconds')


@contextmanager
def connect(path):
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys = ON')
    try:
        with con:
            yield con
    finally:
        con.close()


def current_facts(con, row):
    review = con.execute('SELECT facts_json FROM fact_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1', (row['id'],)).fetchone()
    return json.loads(review['facts_json']) if review else {k: row[k] for k in FACT_FIELDS}


def ensure_event_open(con, event_id):
    row = con.execute("SELECT 1 FROM closures WHERE event_id=? AND status='confirmed'", (event_id,)).fetchone()
    if row:
        raise ApiError(409, 'EVENT_CLOSED', '事件已协调结案，请先填写来源及原因重新处理，再更正业务记录。')
