package com.offlineai.platform.core.document.engine.llm

import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext

/**
 * Use case for generating answers using LLM and RAG
 */
class GenerateAnswerUseCase(
    private val documentRepository: DocumentRepository,
    private val llmOrchestrator: LlmOrchestrator
) {
    
    /**
     * Generate an answer for a query using RAG with citations
     */
    suspend fun execute(query: String): Flow<LlmResponseState> {
        return llmOrchestrator.generateAnswer(query)
    }
}