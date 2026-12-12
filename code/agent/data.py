"""Data access layer: loads every dataset table once and exposes typed lookups ("tools")."""
import csv
import os
import re
import sqlite3
from collections import defaultdict

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DATASET = os.path.join(ROOT, "dataset")


def _rows(db, table):
    con = sqlite3.connect(os.path.join(DATASET, db + ".sqlite"))
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute(f"select * from {table}")]
    con.close()
    return out


class Data:
    def __init__(self):
        self.scopes = {r["scope_id"]: r for r in _rows("case_scopes", "case_scopes")}
        self.scopes_by_case = defaultdict(list)
        for s in self.scopes.values():
            if s["case_id"]:
                self.scopes_by_case[s["case_id"]].append(s)
        self.ads = {r["ad_id"]: r for r in _rows("ads", "ads")}
        self.deliveries = {r["delivery_id"]: r for r in _rows("delivery_report", "delivery_report")}
        self.deliveries_by_scope = defaultdict(list)
        for d in self.deliveries.values():
            self.deliveries_by_scope[d["scope_id"]].append(d)
        self.outcomes_by_delivery = defaultdict(list)
        for r in _rows("outcome_reports", "outcome_reports"):
            self.outcomes_by_delivery[r["delivery_id"]].append(r)
        self.secondary_by_delivery = defaultdict(list)
        for r in _rows("secondary_reports", "secondary_reports"):
            self.secondary_by_delivery[r["delivery_id"]].append(r)
        self.limits_by_scope = defaultdict(list)
        for r in _rows("ad_limits", "ad_limits"):
            self.limits_by_scope[r["scope_id"]].append(r)
        self.ab_rows = _rows("ab_tests", "ab_tests")
        self.ab_by_delivery = defaultdict(list)
        for r in self.ab_rows:
            self.ab_by_delivery[r["delivery_id"]].append(r)
        self.segments_by_delivery = defaultdict(list)
        for r in _rows("video_segment_metrics", "video_segment_metrics"):
            self.segments_by_delivery[r["delivery_id"]].append(r)
        for v in self.segments_by_delivery.values():
            v.sort(key=lambda r: r["segment_start_ms"])
        self.briefs = {}
        bdir = os.path.join(DATASET, "campaign_briefs")
        for fn in os.listdir(bdir):
            text = open(os.path.join(bdir, fn), encoding="utf-8").read()
            m = re.search(r"Campaign ID\*\*\s*`(campaign_\d+)`", text)
            if m:
                self.briefs[m.group(1)] = {"file": fn, "text": text}


def load_requests(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))
