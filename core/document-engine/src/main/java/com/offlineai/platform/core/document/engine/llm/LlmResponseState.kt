package com.offlineai.platform.core.document.engine.llm

import com.offlineai.platform.core.document.engine.models.DocumentChunk

/**
 * States for LLM response generation workflow
 */
sealed class LlmResponseState {
    data object Idle : LlmResponseState()
    data object RetrievingContext : LlmResponseState()
    data class GeneratingTokens(val textStream: kotlinx.coroutines.flow.Flow<String>) : LlmResponseState()
    data class Completed(
        val answer: String,
        val sources: List<DocumentChunk>
    ) : LlmResponseState()
    
    data class Error(val message: String) : LlmResponseState()
}