package com.offlineai.platform.core.document.engine.models

data class DocumentChunk(
    val id: String,
    val documentName: String,
    val pageNumber: Int,
    val content: String,
    val tokenCount: Int
)