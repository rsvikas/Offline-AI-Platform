package com.offlineai.platform.core.document.engine.models

data class KnowledgeStats(
    val documentCount: Int,
    val totalPageCount: Int,
    val totalChunkCount: Int,
    val totalTokenCount: Int
)