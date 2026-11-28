package com.offlineai.platform.app.di

import com.offlineai.platform.core.document.engine.llm.LlmEngine
import com.offlineai.platform.core.document.engine.llm.NativeLlmEngine
import dagger.Binds
import dagger.Module
import dagger.hilt.InstallIn
import dagger.hilt.components.SingletonComponent
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
abstract class LlmModule {

    @Binds
    @Singleton
    abstract fun bindLlmEngine(
        impl: NativeLlmEngine
    ): LlmEngine
}