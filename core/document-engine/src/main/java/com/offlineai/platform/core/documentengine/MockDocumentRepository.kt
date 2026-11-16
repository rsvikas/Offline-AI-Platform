package com.offlineai.platform.core.documentengine

import kotlinx.coroutines.delay

/**
 * Mock implementation to demonstrate the interface
 */
class MockDocumentRepository : DocumentRepository {
    
    override suspend fun getKnowledgeStats(): KnowledgeStats {
        delay(100) // Simulate database call
        return KnowledgeStats(
            totalDocs = 12,
            totalPages = 45,
            totalChunks = 128
        )
    }
    
    override suspend fun getAllDocuments(): List<DocumentInfo> {
        delay(100) // Simulate database call
        return listOf(
            DocumentInfo("doc1", "Legal Contract A", 5),
            DocumentInfo("doc2", "Privacy Policy", 3),
            DocumentInfo("doc3", "Terms of Service", 7),
            DocumentInfo("doc4", "User Agreement", 8),
            DocumentInfo("doc5", "Data Processing Agreement", 4)
        )
    }
}