package com.offlineai.platform.core.document.engine.llm

import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOn
import kotlinx.coroutines.withContext

/**
 * Orchestrates the LLM workflow for RAG-based answers
 *
 * The assistant role is taken from the pack's `manifest.json` (`role_persona`)
 * via [rolePersona] - the app reads it with `PackManifest.load(context)` and
 * passes it in. Nothing here decides a domain: a null/blank persona falls back
 * to [PromptBuilder.DEFAULT_ROLE_PERSONA].
 */
class LlmOrchestrator(
    private val documentRepository: DocumentRepository,
    private val llmEngine: LlmEngine,
    private val rolePersona: String? = null
) {
    
    /**
     * Generate an answer with citations based on query
     * @param query The user question
     * @return Flow of LlmResponseState for UI updates
     */
    fun generateAnswer(query: String): Flow<LlmResponseState> = flow {
        emit(LlmResponseState.RetrievingContext)
        
        // Hybrid search to get relevant document chunks
        val chunks = documentRepository.searchHybrid(query, 5)
        
        if (chunks.isEmpty()) {
            emit(LlmResponseState.Error("No relevant documents found for your query"))
            return@flow
        }
        
        // Build prompt with the pack's persona and citation formatting
        val prompt = PromptBuilder.buildRagPrompt(query, chunks, rolePersona)
        
        // Generate response using LLM
        emit(LlmResponseState.GeneratingTokens(llmEngine.generateText(prompt)))
        
        // In a real implementation, we would:
        // 1. Stream tokens from the LLM
        // 2. Process them into complete answer
        // 3. Return final result with sources
        
        // For now, simulate completion with mock answer
        val finalAnswer = buildMockAnswer(query, chunks)
        emit(LlmResponseState.Completed(finalAnswer, chunks))
    }.flowOn(Dispatchers.IO)
    
    /**
     * Build a mock answer for demonstration purposes
     */
    private fun buildMockAnswer(query: String, chunks: List<DocumentChunk>): String {
        return """
            Based on the provided documents, here's an answer to your question:
            
            "$query"
            
            This answer was constructed using information from the following documents:
            ${chunks.joinToString("\n") { "- [${it.documentName}, Page ${it.pageNumber}]" }}
            
            The response is generated using a hybrid search approach combining keyword and semantic search.
            All factual claims are properly cited with document references.
        """.trimIndent()
    }
}