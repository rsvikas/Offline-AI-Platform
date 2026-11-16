package com.offlineai.platform.ui.documents

import com.offlineai.platform.core.database.entities.DocumentEntity
import com.offlineai.platform.core.document.engine.models.DocumentChunk

sealed class DocumentsUiState {
    data object Idle : DocumentsUiState()
    data object Loading : DocumentsUiState()
    data object Empty : DocumentsUiState()
    data class Documents(val documents: List<DocumentEntity>) : DocumentsUiState()
    data class Results(val results: List<DocumentChunk>) : DocumentsUiState()
    data class Error(val message: String) : DocumentsUiState()
}
