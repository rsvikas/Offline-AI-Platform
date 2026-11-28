from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
SRC = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database"

EMBEDDING_ENTITY = SRC / "entities/EmbeddingEntity.kt"
EMBEDDING_DAO = SRC / "dao/EmbeddingDao.kt"
CHUNK_DAO = SRC / "dao/ChunkDao.kt"
DB_CLASS = SRC / "KnowledgeDatabase.kt"
DB_MODULE = SRC / "DatabaseModule.kt"
REPO = SRC / "DocumentRepository.kt"
CHUNK_FTS = SRC / "entities/ChunkFts.kt"

FILES = {}

FILES[EMBEDDING_ENTITY] = '''package com.offlineai.platform.core.database.entities

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey

@Entity(tableName = "embeddings")
data class EmbeddingEntity(
    @PrimaryKey @ColumnInfo(name = "chunk_id") val chunkId: String,
    @ColumnInfo(name = "embedding") val embedding: ByteArray
)
'''

FILES[EMBEDDING_DAO] = '''package com.offlineai.platform.core.database.dao

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import com.offlineai.platform.core.database.entities.EmbeddingEntity

@Dao
interface EmbeddingDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertAll(embeddings: List<EmbeddingEntity>)

    @Query("SELECT * FROM embeddings WHERE chunk_id IN (:chunkIds)")
    suspend fun getByChunkIds(chunkIds: List<String>): List<EmbeddingEntity>

    @Query("SELECT COUNT(*) FROM embeddings")
    suspend fun getCount(): Int
}
'''

FILES[CHUNK_DAO] = '''package com.offlineai.platform.core.database.dao

import androidx.room.Dao
import androidx.room.Query
import androidx.room.RawQuery
import androidx.sqlite.db.SupportSQLiteQuery
import com.offlineai.platform.core.database.entities.ChunkEntity

@Dao
interface ChunkDao {
    @Query("SELECT * FROM chunks WHERE id = :id")
    suspend fun getChunkById(id: String): ChunkEntity?

    @Query("SELECT * FROM chunks WHERE document_name = :documentName ORDER BY page_number")
    suspend fun getChunksByDocument(documentName: String): List<ChunkEntity>

    @Query("SELECT * FROM chunks")
    suspend fun getAllChunks(): List<ChunkEntity>

    @Query("SELECT * FROM chunks LIMIT :limit")
    suspend fun getChunksWithLimit(limit: Int): List<ChunkEntity>

    // FTS5 table is not a Room entity; it is queried with a raw SQLite query
    @RawQuery(observedEntities = [ChunkEntity::class])
    suspend fun searchByKeyword(query: SupportSQLiteQuery): List<ChunkEntity>

    @RawQuery(observedEntities = [ChunkEntity::class])
    suspend fun searchByVector(query: SupportSQLiteQuery): List<ChunkEntity>

    @Query("SELECT COUNT(*) FROM chunks")
    suspend fun getChunkCount(): Int
}
'''

FILES[DB_CLASS] = '''package com.offlineai.platform.core.database

import androidx.room.Database
import androidx.room.RoomDatabase
import androidx.room.TypeConverters
import com.offlineai.platform.core.database.dao.DocumentDao
import com.offlineai.platform.core.database.dao.ChunkDao
import com.offlineai.platform.core.database.dao.EmbeddingDao
import com.offlineai.platform.core.database.entities.DocumentEntity
import com.offlineai.platform.core.database.entities.ChunkEntity
import com.offlineai.platform.core.database.entities.EmbeddingEntity

@Database(
    entities = [DocumentEntity::class, ChunkEntity::class, EmbeddingEntity::class],
    version = 2,
    exportSchema = true
)
@TypeConverters(DatabaseTypeConverters::class)
abstract class KnowledgeDatabase : RoomDatabase() {
    abstract fun documentDao(): DocumentDao
    abstract fun chunkDao(): ChunkDao
    abstract fun embeddingDao(): EmbeddingDao
}
'''

FILES[DB_MODULE] = '''package com.offlineai.platform.core.database

import android.content.Context
import androidx.room.Room
import com.offlineai.platform.core.database.dao.ChunkDao
import com.offlineai.platform.core.database.dao.DocumentDao
import com.offlineai.platform.core.database.dao.EmbeddingDao
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object DatabaseModule {
    @Provides
    @Singleton
    fun provideDatabase(@ApplicationContext context: Context): KnowledgeDatabase {
        return Room.databaseBuilder(
            context,
            KnowledgeDatabase::class.java,
            "knowledge.db"
        ).createFromAsset("databases/knowledge.db")
        .fallbackToDestructiveMigration()
        .build()
    }

    @Provides
    @Singleton
    fun provideDocumentDao(database: KnowledgeDatabase): DocumentDao = database.documentDao()

    @Provides
    @Singleton
    fun provideChunkDao(database: KnowledgeDatabase): ChunkDao = database.chunkDao()

    @Provides
    @Singleton
    fun provideEmbeddingDao(database: KnowledgeDatabase): EmbeddingDao = database.embeddingDao()

    @Provides
    fun provideIoDispatcher(): CoroutineDispatcher = Dispatchers.IO
}
'''

FILES[REPO] = '''package com.offlineai.platform.core.database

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
            val sql = "SELECT * FROM chunks " +
                "WHERE rowid IN (SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH ? LIMIT ?)"
            val chunkEntities = chunkDao.searchByKeyword(
                SimpleSQLiteQuery(sql, arrayOf(query, limit))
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

for path, content in FILES.items():
    path.write_bytes(content.encode("utf-8"))
    print("wrote", path.name)

if CHUNK_FTS.exists():
    CHUNK_FTS.unlink()
    print("deleted", CHUNK_FTS.name)
else:
    print("ChunkFts.kt already absent")

assert "version = 2" in DB_CLASS.read_text(encoding="utf-8")
assert "EmbeddingEntity::class" in DB_CLASS.read_text(encoding="utf-8")
assert "fallbackToDestructiveMigration()" in DB_MODULE.read_text(encoding="utf-8")
assert "SimpleSQLiteQuery(sql, arrayOf(query, limit))" in REPO.read_text(encoding="utf-8")
assert "SupportSQLiteQuery" in CHUNK_DAO.read_text(encoding="utf-8")
assert not CHUNK_FTS.exists()
print("ALL EDITS OK")