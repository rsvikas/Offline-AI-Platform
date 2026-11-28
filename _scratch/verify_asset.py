import sqlite3
from pathlib import Path

asset = Path("app/src/main/assets/databases/knowledge.db")
print(f"asset exists: {asset.exists()} | size: {asset.stat().st_size:,} bytes")
con = sqlite3.connect(asset)
tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print("tables:", tables)
fts_sql = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_chunks'").fetchone()[0]
print("fts_sql:", " ".join(fts_sql.split()))
print("is FTS4+porter:", "fts4" in fts_sql.lower() and "porter" in fts_sql.lower())
print("user_version:", con.execute("PRAGMA user_version").fetchone()[0])
print("counts (docs/chunks/embeddings/fts):", con.execute(
    "SELECT (SELECT COUNT(*) FROM documents), (SELECT COUNT(*) FROM chunks), "
    "(SELECT COUNT(*) FROM embeddings), (SELECT COUNT(*) FROM fts_chunks)").fetchone())
hits = con.execute("SELECT COUNT(*) FROM chunks WHERE rowid IN "
                   "(SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH 'contr*')").fetchone()[0]
print("MATCH 'contr*' hits:", hits)
print("rowId alignment:", con.execute(
    "SELECT COUNT(*) FROM chunks WHERE rowid != CAST(id AS INTEGER)").fetchone()[0], "mismatches")
print("integrity:", con.execute("PRAGMA integrity_check").fetchone()[0])
con.close()
prev = Path("knowledge.db.previous-build.backup")
print(f"previous-build backup: {prev.exists()} ({prev.stat().st_size if prev.exists() else 0:,} bytes)")