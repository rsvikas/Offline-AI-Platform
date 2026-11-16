package com.offlineai.platform.core.document.engine.models

/**
 * Data class representing LLM model specifications
 */
data class ModelSpec(
    val fileName: String,
    val requiredMemory: Long, // in bytes
    val displayName: String
)