package com.offlineai.platform.core.database.dao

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

    /**
     * Bulk read for semantic search: every chunk vector is ranked in memory
     * (cosine similarity in Kotlin). 27 documents / ~4.3k chunks fit
     * comfortably; revisit with SQL-side ranking if the corpus grows a lot.
     */
    @Query("SELECT * FROM embeddings")
    suspend fun getAll(): List<EmbeddingEntity>

    @Query("SELECT COUNT(*) FROM embeddings")
    suspend fun getCount(): Int
}
