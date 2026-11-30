"""SQLite 连接与建表。

多 worker / 多进程共享同一个库：必须 WAL + busy_timeout，否则并发写会
database is locked。低频写场景下 WAL 足够，不需要引入 Redis。
"""
from __future__ import annotations

from pathlib import Path

import aiosqlite

DDL = """
CREATE TABLE IF NOT EXISTS account (
  uid TEXT PRIMARY KEY, name TEXT NOT NULL, bio TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
  created_at REAL NOT NULL, last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS identity (
  openid TEXT NOT NULL, uid TEXT NOT NULL REFERENCES account(uid),
  source TEXT NOT NULL, last_seen REAL NOT NULL, PRIMARY KEY (openid, source)
);
CREATE INDEX IF NOT EXISTS idx_identity_uid ON identity(uid);
CREATE TABLE IF NOT EXISTS relation (
  from_uid TEXT NOT NULL, to_uid TEXT NOT NULL, affinity INTEGER NOT NULL DEFAULT 0,
  last_act REAL NOT NULL, gift_count INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (from_uid, to_uid)
);
CREATE TABLE IF NOT EXISTS bond (
  bond_id TEXT PRIMARY KEY, uid_a TEXT NOT NULL, uid_b TEXT NOT NULL,
  type TEXT NOT NULL, status TEXT NOT NULL, initiated_by TEXT NOT NULL,
  dissolve_by TEXT, dissolve_at REAL, since REAL NOT NULL,
  affinity INTEGER NOT NULL DEFAULT 0, last_act REAL NOT NULL,
  UNIQUE (uid_a, uid_b)
);
CREATE INDEX IF NOT EXISTS idx_bond_pair ON bond(uid_a, uid_b, status);
CREATE TABLE IF NOT EXISTS bottle (
  id TEXT PRIMARY KEY, author TEXT NOT NULL, content TEXT NOT NULL,
  created_at REAL NOT NULL, picked INTEGER NOT NULL DEFAULT 0,
  replied INTEGER NOT NULL DEFAULT 0, walled INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_bottle_pool ON bottle(walled, picked);
CREATE TABLE IF NOT EXISTS echo (
  id TEXT PRIMARY KEY, bottle_id TEXT NOT NULL, to_uid TEXT NOT NULL,
  content TEXT NOT NULL, read INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_echo_to ON echo(to_uid, read);
CREATE TABLE IF NOT EXISTS rumor (
  id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'public', at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS older (
  uid TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_older_uid ON older(uid, kind);
CREATE TABLE IF NOT EXISTS daily (
  uid TEXT NOT NULL, day TEXT NOT NULL, act TEXT NOT NULL,
  n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (uid, day, act)
);
CREATE TABLE IF NOT EXISTS pending_pick (
  uid TEXT PRIMARY KEY, bottle_id TEXT NOT NULL, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS wall (
  id TEXT PRIMARY KEY, uid TEXT NOT NULL, kind TEXT NOT NULL,
  content TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wall_kind ON wall(kind, at);
CREATE TABLE IF NOT EXISTS capsule (
  id TEXT PRIMARY KEY, uid TEXT NOT NULL, content TEXT NOT NULL,
  due_at REAL NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_capsule_uid ON capsule(uid, delivered);
CREATE TABLE IF NOT EXISTS pending_input (
  key TEXT PRIMARY KEY, action TEXT NOT NULL,
  params TEXT NOT NULL DEFAULT '', at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meet (
  scope TEXT NOT NULL, uid TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (scope, uid)
);
CREATE TABLE IF NOT EXISTS group_activity (
  group_id TEXT NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (group_id, day)
);
CREATE TABLE IF NOT EXISTS inbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL, kind TEXT NOT NULL,
  payload TEXT NOT NULL, created_at REAL NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_inbox_uid ON inbox(uid, delivered);
CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY, v TEXT NOT NULL, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS lamp (
  id INTEGER PRIMARY KEY AUTOINCREMENT, gid TEXT NOT NULL DEFAULT '',
  to_uid TEXT NOT NULL, from_uid TEXT NOT NULL, at REAL NOT NULL,
  seen INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_lamp_to ON lamp(to_uid, seen);
CREATE TABLE IF NOT EXISTS cowrite (
  gid TEXT NOT NULL, uid TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL,
  used INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (gid, uid, at)
);
CREATE TABLE IF NOT EXISTS sea_rule (
  id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT NOT NULL,
  by_uid TEXT NOT NULL, kept INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 0,
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_keep (
  rule_id INTEGER NOT NULL, uid TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (rule_id, uid)
);
"""



# 老库升级：新玩法用到的列，缺什么补什么（SQLite 没有 ADD COLUMN IF NOT EXISTS）
_EXTRA_COLUMNS = {
    "bottle": {
        "space": "TEXT NOT NULL DEFAULT 'near'",     # near 近海 / far 远海
        "depth": "TEXT NOT NULL DEFAULT 'shallow'",  # shallow 浅滩 / deep 深海
        "blind": "INTEGER NOT NULL DEFAULT 0",       # 盲盒瓶
        "status": "TEXT NOT NULL DEFAULT 'floating'",  # waiting 等潮 / floating 在海里
        "released_at": "REAL NOT NULL DEFAULT 0",
        "sealed_until": "REAL NOT NULL DEFAULT 0",   # 封瓶：到点才开
        "sealed_to": "TEXT NOT NULL DEFAULT ''",     # 指定给谁（或 'self' / 'future'）
        "reef_to": "TEXT NOT NULL DEFAULT ''",       # 暗礁：定向搁浅给谁
        "chain": "INTEGER NOT NULL DEFAULT 0",       # 接力了几棒
        "group_id": "TEXT NOT NULL DEFAULT ''",      # 近海是哪个群
        "walled_at": "REAL NOT NULL DEFAULT 0",
    },
    "account": {
        "birthday": "TEXT NOT NULL DEFAULT ''",      # MM-DD
        "only": "TEXT NOT NULL DEFAULT ''",          # cast 只投 / scoop 只捞
        "mood": "TEXT NOT NULL DEFAULT ''",          # 心情印记，只影响配图
    },
}


async def ensure_columns(db: aiosqlite.Connection) -> None:
    for table, cols in _EXTRA_COLUMNS.items():
        cur = await db.execute(f"PRAGMA table_info({table})")
        have = {row[1] for row in await cur.fetchall()}
        for name, ddl in cols.items():
            if name not in have:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    await db.commit()


async def open_db(path: str | Path) -> aiosqlite.Connection:
    p = Path(path)
    if str(p) != ":memory:":
        p.parent.mkdir(parents=True, exist_ok=True)
    db = await aiosqlite.connect(str(p))
    if str(p) != ":memory:":
        await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA busy_timeout=5000")
    await db.execute("PRAGMA synchronous=NORMAL")
    await db.execute("PRAGMA foreign_keys=ON")
    await db.executescript(DDL)
    await db.commit()
    await ensure_columns(db)
    return db
