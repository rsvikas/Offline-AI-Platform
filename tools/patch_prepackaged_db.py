#!/usr/bin/env python3
"""Rebuild the pre-packaged knowledge.db for Room schema v2 (FTS5 + embeddings).

- Rebuilds documents/chunks to Room's exported DDL (schemas/.../2.json)
- Adds embeddings(chunk_id TEXT PK, embedding BLOB) and restores the vectors
  from knowledge.db.backup (repo root)
- Creates an FTS4 (porter) table filled from chunks via explicit docid mapping
- Sets user_version = 2 and self-verifies everything
"""
import json, re, shutil, sqlite3, sys, traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "core/database/schemas/com.offlineai.platform.core.database.KnowledgeDatabase/2.json"
DB = ROOT / "app/src/main/assets/databases/knowledge.db"
VECTORS = ROOT / "knowledge.db.backup"
KEEP = ROOT / "knowledge.db.pre-v2.backup"

def norm(sql): return re.sub(r"\s+", " ", sql).strip()

def sub(sql, table, index=None):
    out = sql.replace("${TABLE_NAME}", table)
    return out.replace("${INDEX_NAME}", index) if index else out

failures = []
def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + (f" :: {detail}" if detail and not ok else ""))
    if not ok: failures.append(name)

if not SCHEMA.exists(): sys.exit(f"Missing {SCHEMA}\nRun: .\\gradlew.bat :core:database:kspDebugKotlin")
if not DB.exists(): sys.exit(f"Missing {DB}")

ent = {e["tableName"]: e for e in json.loads(SCHEMA.read_text(encoding="utf-8"))["database"]["entities"]}
print("Room DDL (v2 export):")
for t in ("documents", "chunks", "embeddings"):
    print("  " + sub(ent[t]["createSql"], t))
    for i in ent[t].get("indices", []):
        print("  " + sub(i["createSql"], t, i["name"]))

shutil.copy2(DB, KEEP)
con = sqlite3.connect(DB)
con.isolation_level = None
con.execute("PRAGMA foreign_keys=OFF")
try:
    con.execute("BEGIN")
    con.execute("DROP TABLE IF EXISTS documents_old")
    con.execute("DROP TABLE IF EXISTS chunks_old")
    con.execute("ALTER TABLE documents RENAME TO documents_old")
    con.execute(sub(ent["documents"]["createSql"], "documents"))
    con.execute("INSERT INTO documents (id, name, page_count) "
                "SELECT id, COALESCE(name,''), COALESCE(page_count,0) FROM documents_old")
    con.execute("DROP TABLE documents_old")
    con.execute("ALTER TABLE chunks RENAME TO chunks_old")
    con.execute(sub(ent["chunks"]["createSql"], "chunks"))
    old_cols = {r[1] for r in con.execute("PRAGMA table_info(chunks_old)")}
    page_expr = "COALESCE(page_number,1)" if "page_number" in old_cols else "1"
    con.execute(f"INSERT INTO chunks (rowId, id, document_id, document_name, page_number, content, token_count) "
                f"SELECT rowid, CAST(id AS TEXT), COALESCE(document_id,''), COALESCE(document_name,''), {page_expr}, "
                f"COALESCE(content,''), COALESCE(token_count,0) FROM chunks_old")
    con.execute("DROP TABLE chunks_old")
    for i in ent["chunks"].get("indices", []):
        con.execute(sub(i["createSql"], "chunks", i["name"]))
    con.execute("DROP TABLE IF EXISTS embeddings")
    con.execute(sub(ent["embeddings"]["createSql"], "embeddings"))
    restored = False
    if VECTORS.exists():
        lit = str(VECTORS).replace("'", "''")
        con.execute(f"ATTACH DATABASE '{lit}' AS bak")
        con.execute("INSERT OR REPLACE INTO embeddings (chunk_id, embedding) "
                    "SELECT CAST(id AS TEXT), embedding FROM bak.chunks WHERE embedding IS NOT NULL")
        restored = True
    else:
        print("WARNING: knowledge.db.backup not found; embeddings will be empty")
    con.execute("DROP TABLE IF EXISTS fts_chunks")
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'fts_chunks_%'").fetchall():
        con.execute(f'DROP TABLE IF EXISTS "{name}"')
    con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks "
                "USING fts4(content, tokenize=porter)")
    con.execute("INSERT INTO fts_chunks(docid, content) SELECT rowId, content FROM chunks")
    con.execute("PRAGMA user_version = 2")
    con.execute("COMMIT")
    if restored:
        con.execute("DETACH DATABASE bak")
except Exception:
    con.execute("ROLLBACK")
    print("PATCH FAILED, original preserved at " + str(KEEP))
    traceback.print_exc()
    sys.exit(2)
con.execute("VACUUM")
con.execute("PRAGMA journal_mode=DELETE")
n_docs, n_chunks, n_emb = con.execute(
    "SELECT (SELECT COUNT(*) FROM documents), (SELECT COUNT(*) FROM chunks), (SELECT COUNT(*) FROM embeddings)").fetchone()
orphans = con.execute("SELECT COUNT(*) FROM chunks WHERE document_id NOT IN (SELECT id FROM documents)").fetchone()[0]
emb_orphans = con.execute("SELECT COUNT(*) FROM embeddings WHERE chunk_id NOT IN (SELECT id FROM chunks)").fetchone()[0]
con.close()
print(f"\nRows: documents={n_docs} chunks={n_chunks} embeddings={n_emb} (vectors restored: {restored})")
print(f"orphan FK rows={orphans}, embeddings without chunk={emb_orphans}")
# ---- verification against Room's exported v2 schema ----
con = sqlite3.connect(DB)
for t in ("documents", "chunks", "embeddings"):
    e = ent[t]
    pk = set(e.get("primaryKey", {}).get("columnNames", []))
    actual = {r[1]: (r[2].upper(), bool(r[3]), r[5]) for r in con.execute(f"PRAGMA table_info({t})")}
    for f in e["fields"]:
        name, aff, nn = f["columnName"], f["affinity"].upper(), bool(f["notNull"])
        got = actual.get(name)
        ok = got is not None and got[0] == aff and got[1] == nn and ((name in pk) == (got[2] > 0))
        check(f"{t}.{name} [{aff} notNull={nn} pk={name in pk}]", ok, f"found={got}")
    extra = set(actual) - {f["columnName"] for f in e["fields"]}
    check(f"{t}: no extra columns", not extra, f"extra={sorted(extra)}")
    want, have = norm(sub(e["createSql"], t)).replace("IF NOT EXISTS ", ""), norm(con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()[0])
    check(f"{t}: CREATE SQL == Room DDL", want == have, f"\n  want={want}\n  have={have}")
    if t == "chunks":
        names = {r[1] for r in con.execute(f"PRAGMA index_list({t})")}
        for i in e.get("indices", []):
            check(f"{t}: index {i['name']}", i["name"] in names, f"have={sorted(names)}")
fts_sql = norm(con.execute(
    "SELECT sql FROM sqlite_master WHERE type='table' AND name='fts_chunks'").fetchone()[0]).lower()
check("fts_chunks is FTS4 (porter), not FTS5",
      "using fts4" in fts_sql and "fts5" not in fts_sql and "tokenize=porter" in fts_sql,
      f"\n  have={fts_sql}")
fts_n = con.execute("SELECT COUNT(*) FROM fts_chunks").fetchone()[0]
check("fts_chunks indexed rows == chunks rows", fts_n == n_chunks, f"fts={fts_n} chunks={n_chunks}")
aligned = con.execute(
    "SELECT COUNT(*) FROM chunks WHERE rowid IN (SELECT rowid FROM fts_chunks)").fetchone()[0]
check("app rowid join covers all chunks", aligned == n_chunks, f"joined={aligned}")
hits = con.execute(
    "SELECT COUNT(*) FROM chunks WHERE rowid IN "
    "(SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH 'contr*')").fetchone()[0]
print(f"  MATCH 'contr*' hits: {hits}")
check("search prefix 'contr*' returns results", hits > 0, f"hits={hits}")
uv = con.execute("PRAGMA user_version").fetchone()[0]
check("user_version == 2", uv == 2, f"got={uv}")
print("integrity:", con.execute("PRAGMA integrity_check").fetchone()[0])
con.close()
print("RESULT: " + ("ALL CHECKS PASSED" if not failures else f"{len(failures)} CHECK(S) FAILED"))
sys.exit(0 if not failures else 1)