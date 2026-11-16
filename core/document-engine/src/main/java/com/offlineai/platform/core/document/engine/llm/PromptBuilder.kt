package com.offlineai.platform.core.document.engine.llm

import com.offlineai.platform.core.document.engine.models.DocumentChunk

/**
 * Builds context-aware prompts with proper citation formatting
 */
object PromptBuilder {
    
    private val SYSTEM_PROMPT = """
        You are a legal research assistant. You must:
        1. Answer questions based strictly on provided legal document context
        2. Every factual claim must be cited with [Document Name, Page X]
        3. If the context doesn't contain sufficient information, clearly state this
        4. Use accurate legal terminology
        5. Format all citations exactly as [Document Name, Page X]
        
        Always add citation tags to any factual information you provide, even if it's just one sentence.
        If your answer relies entirely on one document, cite that document.
        If your answer combines multiple documents, cite all relevant ones.
        
        Context format:
        [Document Name, Page X] - Content snippet
        
        Context provided will contain document snippets that you can reference.
    """.trimIndent()
    
    /**
     * Build a complete prompt with context for LLM generation
     *
     * @param query The user question
     * @param chunks Retrieved document chunks (top 3-5)
     * @return Formatted prompt ready for LLM
     */
    fun buildRagPrompt(query: String, chunks: List<DocumentChunk>): String {
        val contextSections = chunks.joinToString("\n\n") { chunk ->
            "[${chunk.documentName}, Page ${chunk.pageNumber}] - ${chunk.content}"
        }
        
        return """
            $SYSTEM_PROMPT
            
            The user is asking: "$query"
            
            Context provided:
            $contextSections
            
            Please answer the question based ONLY on the provided context.
            If the context doesn't contain enough information, explicitly state this.
            Always cite sources using the exact format [Document Name, Page X].
        """.trimIndent()
    }
    
    /**
     * Build a fallback prompt when no context is available
     */
    fun buildFallbackPrompt(query: String): String {
        return """
            $SYSTEM_PROMPT
            
            The user is asking: "$query"
            
            Context: None available
            No document chunks were retrieved to answer this question.
            
            Please explain that this question cannot be answered with the available legal documents.
        """.trimIndent()
    }
}
