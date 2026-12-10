import os, sqlite3, json
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

def utc():
    return datetime.now(timezone.utc).isoformat()

@contextmanager
def db():
    path = Path(os.environ.get("DB_PATH", "var/offscript.sqlite"))
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("pragma journal_mode=WAL")
        c.execute("pragma foreign_keys=ON")
        with c:
            yield c
    finally:
        c.close()

def init():
    with db() as c:
        c.executescript("""
        create table if not exists batches(
          id text primary key, dry integer not null, summary integer default 0
        );
        create table if not exists leads(
          id integer primary key, batch text not null references batches(id),
          email text not null, meta text not null, source text, raw text,
          turns text, angle text, draft text, qa text, rev integer default 0,
          state text not null default 'BUILD', note text default '',
          slot text, unique(email)
        );
        create table if not exists usage(
          id integer primary key, lead integer references leads(id),
          service text, input_tokens integer, output_tokens integer,
          usd real, at text
        );
        create table if not exists suppression(email text primary key);
        create table if not exists edits(
          prompt integer primary key, lead integer not null, rev integer not null
        );
        """)

def rows(sql, *args):
    with db() as c:
        return [dict(x) for x in c.execute(sql, args)]

def run(sql, *args):
    with db() as c:
        return c.execute(sql, args).rowcount

def one(i):
    return rows("select * from leads where id=?", i)[0]

def dump(obj):
    return json.dumps(obj, ensure_ascii=False)

def charge(i, service, cost, a=0, b=0):
    run("insert into usage(lead,service,input_tokens,output_tokens,usd,at)"
        " values(?,?,?,?,?,?)", i, service, a, b, cost, utc())

def budget(i, estimate):
    spent = rows("select coalesce(sum(usd),0) s from usage where lead=?", i)[0]["s"]
    if spent + estimate > float(os.getenv("PROSPECT_BUDGET", ".15")):
        raise ValueError("Prospect cost ceiling reached")
