package com.offlineai.platform.app.viewmodel

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offlineai.platform.core.documentengine.DocumentRepository
import com.offlineai.platform.core.documentengine.DocumentInfo
import com.offlineai.platform.core.documentengine.KnowledgeStats
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

class DocumentsViewModel(
    private val documentRepository: DocumentRepository
) : ViewModel() {

    private val _documents = MutableStateFlow<List<DocumentInfo>>(emptyList())
    val documents: StateFlow<List<DocumentInfo>> = _documents.asStateFlow()

    private val _stats = MutableStateFlow<KnowledgeStats?>(null)
    val stats: StateFlow<KnowledgeStats?> = _stats.asStateFlow()

    private val _isLoading = MutableStateFlow(true)
    val isLoading: StateFlow<Boolean> = _isLoading.asStateFlow()

    private val _searchTerm = MutableStateFlow("")
    val searchTerm: StateFlow<String> = _searchTerm.asStateFlow()

    init {
        loadInitialData()
    }

    private fun loadInitialData() {
        viewModelScope.launch {
            try {
                // Load stats from repository
                _stats.value = documentRepository.getKnowledgeStats()
                
                // Load documents from repository  
                _documents.value = documentRepository.getAllDocuments()
                
                _isLoading.value = false
            } catch (e: Exception) {
                _isLoading.value = false
                // Handle error appropriately
            }
        }
    }

    fun setSearchTerm(term: String) {
        _searchTerm.value = term
        // In a full implementation, you would filter documents here
    }
}