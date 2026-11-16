package com.offlineai.platform.core.database

import androidx.room.Database
import androidx.room.RoomDatabase
import androidx.room.TypeConverters
import com.offlineai.platform.core.database.dao.ChatHistoryDao
import com.offlineai.platform.core.database.dao.ChunkDao
import com.offlineai.platform.core.database.dao.DocumentDao
import com.offlineai.platform.core.database.dao.EmbeddingDao
import com.offlineai.platform.core.database.entities.ChatHistoryEntity
import com.offlineai.platform.core.database.entities.ChunkEntity
import com.offlineai.platform.core.database.entities.DocumentEntity
import com.offlineai.platform.core.database.entities.EmbeddingEntity

@Database(
    entities = [
        DocumentEntity::class,
        ChunkEntity::class,
        EmbeddingEntity::class,
        ChatHistoryEntity::class
    ],
    version = 3,
    exportSchema = false
)
@TypeConverters(DatabaseTypeConverters::class)
abstract class KnowledgeDatabase : RoomDatabase() {
    abstract fun documentDao(): DocumentDao
    abstract fun chunkDao(): ChunkDao
    abstract fun embeddingDao(): EmbeddingDao
    abstract fun chatHistoryDao(): ChatHistoryDao
}
