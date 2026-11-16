package com.offlineai.platform.ui.documents

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.document.engine.llm.LlmResponseState
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import javax.inject.Inject

@HiltViewModel
class DocumentsViewModel @Inject constructor(
    private val documentRepository: DocumentRepository
) : ViewModel() {

    private val _query = MutableStateFlow("")
    val query: StateFlow<String> = _query.asStateFlow()

    private val _uiState = MutableStateFlow<DocumentsUiState>(DocumentsUiState.Idle)
    val uiState: StateFlow<DocumentsUiState> = _uiState.asStateFlow()

    private val _searchResults = MutableStateFlow<List<DocumentChunk>>(emptyList())
    val searchResults: StateFlow<List<DocumentChunk>> = _searchResults.asStateFlow()

    private val _answerState = MutableStateFlow<LlmResponseState>(LlmResponseState.Idle)
    val answerState: StateFlow<LlmResponseState> = _answerState.asStateFlow()

    private val _answerQuery = MutableStateFlow("")
    val answerQuery: StateFlow<String> = _answerQuery.asStateFlow()

    private var loadJob: Job? = null

    init {
        loadDocuments()
    }

    private fun loadDocuments() {
        loadJob?.cancel()
        loadJob = viewModelScope.launch {
            _uiState.value = DocumentsUiState.Loading
            documentRepository.observeDocuments().collect { documents ->
                _uiState.value = if (documents.isEmpty()) DocumentsUiState.Empty
                else DocumentsUiState.Documents(documents)
            }
        }
    }

    fun onQueryChanged(newQuery: String) {
        _query.value = newQuery
        searchDocuments(newQuery)
    }

    private fun searchDocuments(query: String) {
        if (query.isBlank()) {
            loadDocuments()
            return
        }
        loadJob?.cancel()
        loadJob = viewModelScope.launch {
            _uiState.value = DocumentsUiState.Loading
            try {
                val chunks = documentRepository.searchHybrid(query, 5)
                _searchResults.value = chunks
                _uiState.value =
                    if (chunks.isEmpty()) DocumentsUiState.Empty else DocumentsUiState.Results(chunks)
            } catch (e: CancellationException) {
                // Rapid typing cancels the previous search job. That is normal
                // coroutine cancellation, not a search failure - rethrow so the
                // job completes silently and no "StandaloneCoroutine was
                // cancelled" Error state (and therefore no toast) is produced.
                throw e
            } catch (e: Exception) {
                _uiState.value = DocumentsUiState.Error(e.message ?: "Search failed")
            }
        }
    }

    fun onAnswerQueryChanged(newQuery: String) {
        _answerQuery.value = newQuery
    }

    fun generateAnswer() {
        viewModelScope.launch {
            val query = _answerQuery.value
            if (query.isBlank()) return@launch
            _answerState.value = LlmResponseState.RetrievingContext
            try {
                // Placeholder until the real LLM pipeline is wired in
                _answerState.value = LlmResponseState.Completed(
                    "This would be the generated answer with citations.",
                    emptyList()
                )
            } catch (e: Exception) {
                _answerState.value = LlmResponseState.Error(e.message ?: "Failed to generate answer")
            }
        }
    }

    fun clearSearch() {
        _query.value = ""
        loadDocuments()
    }
}
