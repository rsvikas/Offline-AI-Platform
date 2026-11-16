package com.offlineai.platform.core.database

import android.content.Context
import androidx.room.Room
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
    @Singleton
    fun provideChatHistoryDao(database: KnowledgeDatabase): ChatHistoryDao = database.chatHistoryDao()

    @Provides
    fun provideIoDispatcher(): CoroutineDispatcher = Dispatchers.IO
}
