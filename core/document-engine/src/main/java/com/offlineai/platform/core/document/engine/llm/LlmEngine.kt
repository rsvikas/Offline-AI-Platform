package com.offlineai.platform.core.document.engine.llm

import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow

/**
 * Interface for LLM engine operations
 */
interface LlmEngine {
    /**
     * Initialize the LLM model
     * @param modelPath Path to the GGUF model file
     * @param nCtx Context length for the model
     * @param nThreads Number of threads to use
     * @return True if initialization successful
     */
    suspend fun initialize(modelPath: String, nCtx: Int = 2048, nThreads: Int = 4): Boolean
    
    /**
     * Load the LLM model from file
     * @param modelPath Path to the GGUF model file
     * @return True if load successful
     */
    suspend fun loadModel(modelPath: String): Boolean
    
    /**
     * Generate text based on prompt
     * @param prompt The prompt to generate text from
     * @param maxTokens Maximum number of tokens to generate
     * @return Flow of generated tokens
     */
    fun generateText(prompt: String, maxTokens: Int = 512): Flow<String>
    
    /**
     * Get model information
     * @return Model info string
     */
    suspend fun getModelInfo(): String
    
    /**
     * Cleanup resources
     */
    suspend fun cleanup()
}