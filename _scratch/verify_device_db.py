import json
import sqlite3
import subprocess
from pathlib import Path

ADB = r"C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe"
SCHEMA = Path("core/database/schemas/com.offlineai.platform.core.database.KnowledgeDatabase/2.json")
EXPECTED_HASH = json.loads(SCHEMA.read_text(encoding="utf-8"))["database"]["identityHash"]

def pull(remote):
    result = subprocess.run(
        [ADB, "exec-out", "run-as", "com.offlineai.platform", "cat", remote],
        capture_output=True)
    return result.stdout

for attempt in range(1, 7):
    main = pull("databases/knowledge.db")
    wal = pull("databases/knowledge.db-wal")
    print(f"attempt {attempt}: main={len(main):,} bytes, wal={len(wal):,} bytes")
    Path("pull_main.db").write_bytes(main)
    Path("pull_main.db-wal").write_bytes(wal)
    try:
        conn = sqlite3.connect("pull_main.db")
        rm = conn.execute("SELECT * FROM room_master_table").fetchall()
        uv = conn.execute("PRAGMA user_version").fetchone()[0]
        counts = conn.execute(
            "SELECT (SELECT COUNT(*) FROM documents), (SELECT COUNT(*) FROM chunks), "
            "(SELECT COUNT(*) FROM embeddings)").fetchone()
        fts = conn.execute("SELECT COUNT(*) FROM fts_chunks").fetchone()[0]
        emb_orphans = conn.execute(
            "SELECT COUNT(*) FROM embeddings WHERE chunk_id NOT IN (SELECT id FROM chunks)").fetchone()[0]
        fts_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_chunks'").fetchone()[0].lower()
        integ = conn.execute("PRAGMA integrity_check").fetchone()[0]
        conn.close()
        is_fts4 = "using fts4" in fts_sql and "fts5" not in fts_sql and "tokenize=porter" in fts_sql
        if integ == "ok" and rm and uv == 2 and is_fts4:
            print("room_master_table:", rm)
            print("identity matches v2 export:", rm[0][1] == EXPECTED_HASH)
            print("user_version:", uv)
            print("docs/chunks/embeddings:", counts)
            print("fts rows:", fts, "| fts4+porter:", is_fts4)
            hits = sqlite3.connect("pull_main.db").execute(
                "SELECT COUNT(*) FROM chunks WHERE rowid IN "
                "(SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH 'contr*')").fetchone()[0]
            print("on-device copy: MATCH 'contr*' hits:", hits)
            print("embeddings without chunk:", emb_orphans)
            print("integrity:", integ)
            raise SystemExit(0)
        print("retry: verification not satisfied")
    except sqlite3.DatabaseError as e:
        print("retry:", e)
raise SystemExit("on-device verification failed after retries")
conn.close()