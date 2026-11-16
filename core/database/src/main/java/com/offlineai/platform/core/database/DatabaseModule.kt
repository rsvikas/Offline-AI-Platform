package com.offlineai.platform.core.database

import android.content.Context
import androidx.room.Room
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase
import com.offlineai.platform.core.database.dao.ChatHistoryDao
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

    private val MIGRATION_2_3 = object : Migration(2, 3) {
        override fun migrate(db: SupportSQLiteDatabase) {
            db.execSQL(
                """
                CREATE TABLE IF NOT EXISTS `chat_history` (
                    `id` INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
                    `question` TEXT NOT NULL,
                    `answer` TEXT NOT NULL,
                    `timestamp_ms` INTEGER NOT NULL,
                    `document_name` TEXT,
                    `page_number` INTEGER
                )
                """.trimIndent()
            )
        }
    }

    @Provides
    @Singleton
    fun provideDatabase(@ApplicationContext context: Context): KnowledgeDatabase {
        return Room.databaseBuilder(
            context,
            KnowledgeDatabase::class.java,
            "knowledge.db"
        ).createFromAsset("databases/knowledge.db")
        .addMigrations(MIGRATION_2_3)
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
    @Singleton
    fun provideChatHistoryDao(database: KnowledgeDatabase): ChatHistoryDao = database.chatHistoryDao()

    @Provides
    fun provideIoDispatcher(): CoroutineDispatcher = Dispatchers.IO
}
