from pathlib import Path
import re

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
REPO = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/DocumentRepository.kt"
PATCH = ROOT / "tools/patch_prepackaged_db.py"

REPO_NEW = '''package com.offlineai.platform.core.database

import androidx.sqlite.db.SimpleSQLiteQuery
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext
import javax.inject.Inject
import com.offlineai.platform.core.database.entities.DocumentEntity
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import com.offlineai.platform.core.database.dao.DocumentDao
import com.offlineai.platform.core.database.dao.ChunkDao

interface DocumentRepository {
    fun observeDocuments(): Flow<List<DocumentEntity>>
    suspend fun getDocumentCount(): Int
    suspend fun searchKeywords(query: String, limit: Int = 5): List<DocumentChunk>
    suspend fun searchSemantic(query: String, limit: Int = 10): List<DocumentChunk>
    suspend fun searchHybrid(query: String, limit: Int = 5): List<DocumentChunk>
}

class DocumentRepositoryImpl @Inject constructor(
    private val documentDao: DocumentDao,
    private val chunkDao: ChunkDao,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO
) : DocumentRepository {

    override fun observeDocuments() = documentDao.observeDocuments()

    override suspend fun getDocumentCount() = documentDao.getDocumentCount()

    override suspend fun searchKeywords(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmed = query.trim()
            if (trimmed.isEmpty()) {
                return@withContext emptyList<DocumentChunk>()
            }
            // FTS4 matches whole tokens; append * so "contr" finds "contract" etc.
            val ftsQuery = if (trimmed.endsWith("*")) trimmed else "$trimmed*"
            val sql = "SELECT * FROM chunks " +
                "WHERE rowid IN (SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH ? LIMIT ?)"
            val chunkEntities = chunkDao.searchByKeyword(
                SimpleSQLiteQuery(sql, arrayOf(ftsQuery, limit))
            )
            chunkEntities.map { chunkEntity ->
                DocumentChunk(
                    id = chunkEntity.id,
                    documentName = chunkEntity.documentName,
                    pageNumber = chunkEntity.pageNumber,
                    content = chunkEntity.content,
                    tokenCount = chunkEntity.tokenCount
                )
            }
        }
    }

    override suspend fun searchSemantic(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            // Placeholder for semantic search implementation
            emptyList()
        }
    }

    override suspend fun searchHybrid(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            // Placeholder for hybrid search implementation
            searchKeywords(query, limit)
        }
    }
}
'''
REPO.write_bytes(REPO_NEW.encode("utf-8"))
print("wrote DocumentRepository.kt (FTS4 + prefix query)")

# ---- patch the patch script: fts5 -> fts4 ----
src = PATCH.read_text(encoding="utf-8")

old_ddl = "USING fts5(content, content='chunks', content_rowid='rowId')"
new_ddl = "USING fts4(content, tokenize=porter)"
assert src.count(old_ddl) == 1, "fts5 DDL not found"
src = src.replace(old_ddl, new_ddl)

old_fill = "INSERT INTO fts_chunks(fts_chunks) VALUES('rebuild')"
new_fill = "INSERT INTO fts_chunks(docid, content) SELECT rowId, content FROM chunks"
assert src.count(old_fill) == 1, "fts5 rebuild insert not found"
src = src.replace(old_fill, new_fill)

lines = src.splitlines(keepends=True)
i = next(k for k, l in enumerate(lines) if "FTS5 external-content on chunks" in l)
assert 'using fts5" in fts_sql' in lines[i + 1] and "have={fts_sql}" in lines[i + 2]
lines[i:i + 3] = [
    'check("fts_chunks is FTS4 (porter), not FTS5",\n',
    '      "using fts4" in fts_sql and "fts5" not in fts_sql and "tokenize=porter" in fts_sql,\n',
    '      f"\\n  have={fts_sql}")\n',
]
j = next(k for k, l in enumerate(lines) if "fts_chunks indexed rows == chunks rows" in l)
lines[j + 1:j + 1] = [
    'aligned = con.execute(\n',
    '    "SELECT COUNT(*) FROM chunks WHERE rowid IN (SELECT rowid FROM fts_chunks)").fetchone()[0]\n',
    'check("app rowid join covers all chunks", aligned == n_chunks, f"joined={aligned}")\n',
    'hits = con.execute(\n',
    '    "SELECT COUNT(*) FROM chunks WHERE rowid IN "\n',
    '    "(SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH \'contr*\')").fetchone()[0]\n',
    'print(f"  MATCH \'contr*\' hits: {hits}")\n',
    'check("search prefix \'contr*\' returns results", hits > 0, f"hits={hits}")\n',
]
for k, l in enumerate(lines):
    if "Replaces the FTS4 table with an FTS5 external-content table" in l:
        lines[k] = l.replace(
            "Replaces the FTS4 table with an FTS5 external-content table on chunks",
            "Creates an FTS4 (porter) table filled from chunks via explicit docid mapping")
    if "# FTS5 external-content table on chunks" in l:
        lines[k] = l.replace("# FTS5 external-content table on chunks",
                             "# FTS4 (porter) table filled from chunks")

src = "".join(lines)
assert "USING fts5" not in src, "fts5 DDL still present"
assert "fts5(" not in src, "fts5 module still referenced"
assert "fts4(content, tokenize=porter)" in src
assert "docid, content) SELECT rowId, content FROM chunks" in src
assert "contr*" in src
PATCH.write_bytes(src.encode("utf-8"))
print("patched patch_prepackaged_db.py (FTS4 + docid fill + contr* verification)")