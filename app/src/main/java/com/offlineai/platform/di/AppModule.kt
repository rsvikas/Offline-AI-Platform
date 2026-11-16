package com.offlineai.platform.di

import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.database.DocumentRepositoryImpl
import dagger.Binds
import dagger.Module
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
abstract class AppModule {
    @Binds
    @Singleton
    abstract fun bindDocumentRepository(repository: DocumentRepositoryImpl): DocumentRepository
}