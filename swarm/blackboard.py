"""Shared state. Agents never talk to each other directly; they read and write these tables."""
import json
import time

from ground.store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS sw_snapshots(id INTEGER PRIMARY KEY, name TEXT, tick INTEGER, data TEXT, at REAL);
CREATE INDEX IF NOT EXISTS sw_snap ON sw_snapshots(name, id);
CREATE TABLE IF NOT EXISTS sw_findings(id INTEGER PRIMARY KEY, topic TEXT, summary TEXT, evidence TEXT,
  importance INTEGER, tick INTEGER, at REAL, used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sw_briefs(id INTEGER PRIMARY KEY, industry TEXT, stance TEXT, view TEXT, next_step TEXT,
  tick INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS sw_trends(name TEXT, tick INTEGER, value REAL, PRIMARY KEY(name, tick));
CREATE TABLE IF NOT EXISTS sw_goals(id INTEGER PRIMARY KEY, objective TEXT, node TEXT, budget_usd REAL,
  horizon_ticks INTEGER, reason TEXT, status TEXT, round INTEGER DEFAULT 1, at REAL);
CREATE TABLE IF NOT EXISTS sw_designs(id INTEGER PRIMARY KEY, goal_id INTEGER, round INTEGER, name TEXT, node TEXT,
  modules TEXT, mass_t REAL, cost_usd REAL, rationale TEXT, status TEXT, at REAL);
CREATE TABLE IF NOT EXISTS sw_tests(id INTEGER PRIMARY KEY, design_id INTEGER UNIQUE, passed INTEGER, result TEXT,
  feedback TEXT, at REAL);
CREATE TABLE IF NOT EXISTS sw_plans(id INTEGER PRIMARY KEY, goal_id INTEGER, design_id INTEGER, mission TEXT,
  digest TEXT, cap_usd REAL, status TEXT, live INTEGER DEFAULT 0, at REAL);
CREATE TABLE IF NOT EXISTS sw_decisions(id INTEGER PRIMARY KEY, plan_id INTEGER, digest TEXT, decision TEXT,
  note TEXT, at REAL);
CREATE TABLE IF NOT EXISTS sw_owner_notes(id INTEGER PRIMARY KEY, text TEXT, at REAL, used INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sw_messages(id INTEGER PRIMARY KEY, kind TEXT, title_en TEXT, title_zh TEXT,
  body_en TEXT, body_zh TEXT, plan_id INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS sw_runs(id INTEGER PRIMARY KEY, role TEXT, ok INTEGER, turns INTEGER, cost_usd REAL,
  summary TEXT, at REAL);
"""


class Blackboard:
    def __init__(self, path=None):
        self.store = Store(path)
        self.db = self.store.db
        self.db.executescript(SCHEMA)

    def add(self, table, **row):
        row.setdefault("at", time.time())
        row = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in row.items()}
        with self.db:
            return self.db.execute(
                f"INSERT INTO sw_{table}({','.join(row)}) VALUES({','.join('?' * len(row))})",
                tuple(row.values())).lastrowid

    def rows(self, sql, *args):
        return [dict(r) for r in self.db.execute(sql, args)]

    def one(self, sql, *args):
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql, *args):
        with self.db:
            return self.db.execute(sql, args).rowcount

    def snapshot(self, name):
        row = self.one("SELECT * FROM sw_snapshots WHERE name=? ORDER BY id DESC LIMIT 1", name)
        return row and {"tick": row["tick"], "at": row["at"], "data": json.loads(row["data"])}

    def add_snapshot(self, name, tick, data, keep=40):
        self.add("snapshots", name=name, tick=tick, data=data)
        self.run("DELETE FROM sw_snapshots WHERE name=? AND id NOT IN "
                 "(SELECT id FROM sw_snapshots WHERE name=? ORDER BY id DESC LIMIT ?)", name, name, keep)

    def claude_cost_24h(self):
        return self.one("SELECT COALESCE(SUM(cost_usd),0) c FROM sw_runs WHERE at>?", time.time() - 86400)["c"]

    def cash(self):
        pulse = self.store.latest("telemetry_pulse")
        return pulse and pulse["data"]["cash"]
