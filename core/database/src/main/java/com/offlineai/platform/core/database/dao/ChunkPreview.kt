package com.offlineai.platform.core.database.dao

data class ChunkPreview(
    val id: String,
    val pageNumber: Int,
    val tokenCount: Int,
    val preview: String
)