package com.offlineai.platform.core.llm

import android.content.Context
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext

/**
 * Main interface for LLM runtime implementations
 */
interface LlmRuntime {
    suspend fun generateResponse(prompt: String, maxTokens: Int = 512): String
}

/**
 * Data class representing a chunk retrieved through RAG
 */
data class RagChunk(
    val id: String,
    val documentName: String,
    val pageNumber: Int,
    val content: String,
    val score: Float
)

/**
 * Citation data structure for source attribution
 */
data class Citation(
    val documentName: String,
    val pageNumber: Int
)

/**
 * LLM Response State for UI consumption
 */
sealed class LlmResponseState {
    data class Loading(val progress: Int = 0) : LlmResponseState()
    data class Success(
        val response: String,
        val citations: List<Citation>
    ) : LlmResponseState()
    
    data class Failure(val error: String) : LlmResponseState()
}

/**
 * Prompt Builder for formatting queries with context
 */
class PromptBuilder {
    
    companion object {
        private const val SYSTEM_PROMPT_TEMPLATE = """
You are an AI assistant with strong contextual awareness. 
Base all responses on the provided context chunks. 
Every factual assertion must be cite the source with [Document Name, Page X].

Context chunks:
%s

User Question: %s

Instructions:
- Only use information from provided context chunks
- If context lacks evidence for an assertion, explicitly refuse
- Format citations as [Document Name, Page X]
- Don't speculate beyond what's in provided documents
- Respond concisely but informatively

Answer:""".trimIndent()
        
        private const val REFUSAL_TEXT = "I cannot answer this question based on the provided documents. The information is not available in the context."
        
        /**
         * Builds a formatted prompt with retrieved chunks and user query
         */
        fun buildPrompt(chunks: List<RagChunk>, query: String): String {
            val formattedChunks = chunks.joinToString("\n\n---\n\n") { 
                "[${it.documentName}, Page ${it.pageNumber}]: ${it.content}"
            }
            return SYSTEM_PROMPT_TEMPLATE.format(formattedChunks, query)
        }
        
        /**
         * Checks if LLM response is appropriate based on context availability
         */
        fun isResponseAcceptable(response: String, chunks: List<RagChunk>): Boolean {
            return chunks.isNotEmpty()
        }
        
        /**
         * Returns refusal text when context is insufficient
         */
        fun getRefusalResponse(): String {
            return REFUSAL_TEXT
        }
    }
}