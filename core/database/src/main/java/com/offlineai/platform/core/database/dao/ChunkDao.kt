package com.offlineai.platform.core.database.dao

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
