package com.offlineai.platform.core.document.engine

import java.util.UUID

data class DocumentChunk(
    val id: String = UUID.randomUUID().toString(),
    val documentName: String,
    val pageNumber: Int,
    val content: String,
    val tokenCount: Int
)