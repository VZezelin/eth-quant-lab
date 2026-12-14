import contextlib
from decimal import Decimal
import json
import os
import sqlite3
import time
from pathlib import Path

def now_ms():
    return time.time_ns() // 1_000_000

def enc(value):
    def numeric(item):
        if isinstance(item,Decimal):
            return int(item) if item==item.to_integral_value() else float(item)
        raise TypeError(f"Unsupported JSON type {type(item).__name__}")
    return json.dumps(value, separators=(",",":"), sort_keys=True, allow_nan=False, default=numeric)

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS archives (kind TEXT NOT NULL, period TEXT NOT NULL, sha TEXT NOT NULL, data BYTEA NOT NULL, n BIGINT NOT NULL, size BIGINT NOT NULL, gaps BIGINT NOT NULL, PRIMARY KEY(kind,period));
CREATE TABLE IF NOT EXISTS archive_audits (period TEXT NOT NULL,sha TEXT NOT NULL,PRIMARY KEY(period,sha));
CREATE TABLE IF NOT EXISTS gaps (a BIGINT NOT NULL,b BIGINT NOT NULL,cursor_t BIGINT NOT NULL,found BIGINT NOT NULL DEFAULT 0,status TEXT NOT NULL,retry_at BIGINT NOT NULL DEFAULT 0,PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS candles (tf TEXT NOT NULL, t BIGINT NOT NULL, o DOUBLE PRECISION NOT NULL,h DOUBLE PRECISION NOT NULL,l DOUBLE PRECISION NOT NULL,c DOUBLE PRECISION NOT NULL,v DOUBLE PRECISION NOT NULL,q DOUBLE PRECISION NOT NULL, n BIGINT NOT NULL, PRIMARY KEY(tf,t));
CREATE TABLE IF NOT EXISTS tape (id BIGINT PRIMARY KEY, t BIGINT NOT NULL, price DOUBLE PRECISION NOT NULL, qty DOUBLE PRECISION NOT NULL, buyer_maker INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS tape_t ON tape(t);
CREATE TABLE IF NOT EXISTS books (t BIGINT PRIMARY KEY, u BIGINT NOT NULL, bid DOUBLE PRECISION NOT NULL, ask DOUBLE PRECISION NOT NULL, bq DOUBLE PRECISION NOT NULL, aq DOUBLE PRECISION NOT NULL, levels TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS book_features (t BIGINT PRIMARY KEY,n BIGINT NOT NULL,sum_imb DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, kind TEXT NOT NULL, args TEXT NOT NULL, due BIGINT NOT NULL, lease BIGINT NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'ready', error TEXT);
CREATE INDEX IF NOT EXISTS jobs_due ON jobs(state,due);
CREATE TABLE IF NOT EXISTS versions (id TEXT PRIMARY KEY, created BIGINT NOT NULL, spec TEXT NOT NULL, parent TEXT, method TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS experiments (id TEXT PRIMARY KEY, version TEXT NOT NULL, stage TEXT NOT NULL, ts BIGINT NOT NULL, from_t BIGINT NOT NULL, to_t BIGINT NOT NULL, result TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS exp_by_stage ON experiments(stage,ts);
CREATE TABLE IF NOT EXISTS cohorts (start_t BIGINT PRIMARY KEY, end_t BIGINT UNIQUE NOT NULL, members TEXT NOT NULL, sealed BIGINT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS accounts (id TEXT PRIMARY KEY, role TEXT NOT NULL, opened BIGINT NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signals (version TEXT NOT NULL, t BIGINT NOT NULL, target DOUBLE PRECISION NOT NULL, reason TEXT NOT NULL,status TEXT NOT NULL, PRIMARY KEY(version,t));
CREATE TABLE IF NOT EXISTS fills (version TEXT NOT NULL, t BIGINT NOT NULL, signal_t BIGINT NOT NULL, side TEXT NOT NULL,price DOUBLE PRECISION NOT NULL,qty DOUBLE PRECISION NOT NULL,fee DOUBLE PRECISION NOT NULL,pnl DOUBLE PRECISION, reason TEXT NOT NULL, PRIMARY KEY(version,signal_t,t));
CREATE TABLE IF NOT EXISTS marks (version TEXT NOT NULL,t BIGINT NOT NULL,equity DOUBLE PRECISION NOT NULL,eth DOUBLE PRECISION NOT NULL,usdt DOUBLE PRECISION NOT NULL,dd DOUBLE PRECISION NOT NULL, PRIMARY KEY(version,t));
CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, t BIGINT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_t ON events(t);
CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY,t BIGINT NOT NULL,kind TEXT NOT NULL, body TEXT NOT NULL,delivery TEXT NOT NULL);
"""

class Store:
    def __init__(self, url, initialize=True):
        self.pg = url.startswith(("postgresql://","postgres://"))
        if self.pg:
            import psycopg
            from psycopg.rows import dict_row
            self.con = psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=8)
        else:
            if not url.startswith("sqlite:///"):
                raise ValueError("Unsupported database scheme")
            path = url[len("sqlite:///"):]
            if path != ":memory:":
                Path(path).parent.mkdir(parents=True,exist_ok=True)
            self.con = sqlite3.connect(path, isolation_level=None, timeout=20)
            self.con.row_factory = sqlite3.Row
            self.con.execute("PRAGMA journal_mode=WAL")
            self.con.execute("PRAGMA busy_timeout=20000")
        if initialize:
            with self.tx():
                if self.pg:
                    self.sql("SELECT pg_advisory_xact_lock(575621912)")
                for stmt in SCHEMA.strip().split(";"):
                    if stmt.strip():
                        self.sql(stmt)

    def sql(self, s, args=()):
        return self.con.execute(s.replace("?","%s") if self.pg else s,tuple(args))

    def many(self,s,rows):
        with contextlib.closing(self.con.cursor()) as cur:
            cur.executemany(s.replace("?","%s") if self.pg else s,rows)

    def rows(self,s,args=()):
        return [dict(x) for x in self.sql(s,args).fetchall()]

    def row(self,s,args=()):
        r=self.sql(s,args).fetchone()
        return dict(r) if r is not None else None

    def val(self,s,args=(),default=None):
        r=self.row(s,args)
        return next(iter(r.values())) if r else default

    def get(self,k,default=None):
        v=self.val("SELECT v FROM kv WHERE k=?",(k,))
        return default if v is None else json.loads(v)

    def set(self,k,v):
        self.sql("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",(k,enc(v)))

    @contextlib.contextmanager
    def tx(self):
        if self.pg:
            with self.con.transaction():
                yield
        else:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.con.rollback()
                raise
            else:
                self.con.commit()

    def enqueue(self,ident,kind,args,t=0):
        self.sql("INSERT INTO jobs(id,kind,args,due) VALUES (?,?,?,?) ON CONFLICT DO NOTHING",(ident,kind,enc(args),t))

    def claim(self,t,seconds=600,*,allow_tape=True):
        with self.tx():
            suffix = " FOR UPDATE SKIP LOCKED" if self.pg else ""
            # Unix retry timestamps must not sort behind the entire initial tape backlog.
            tape = "" if allow_tape else " AND substr(id,1,5)<>'tape/'"
            r=self.row("SELECT * FROM jobs WHERE state='ready' AND due<=? AND lease<=?"+tape+
                       " ORDER BY CASE WHEN substr(id,1,5)='bars/' THEN 0 ELSE 1 END,due,id LIMIT 1"+suffix,(t,t))
            if r:
                self.sql("UPDATE jobs SET lease=?,tries=tries+1 WHERE id=?",(t+seconds*1000,r["id"]))
            return r

    def event(self,kind,msg,stamp=None):
        import hashlib
        t=now_ms() if stamp is None else stamp
        key=hashlib.sha256(f"{t}/{kind}/{msg}".encode()).hexdigest()[:26]
        self.sql("INSERT INTO events VALUES (?,?,?,?) ON CONFLICT DO NOTHING",(key,t,kind,msg))

    def close(self):
        self.con.close()
