package com.offlineai.platform.core.documentengine

import androidx.room.Dao
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

/**
 * Data class representing knowledge statistics
 */
data class KnowledgeStats(
    val totalDocs: Int,
    val totalPages: Int,
    val totalChunks: Int
)

/**
 * Data class representing document metadata
 */
data class DocumentInfo(
    val id: String,
    val name: String,
    val pageCount: Int
)

/**
 * DAO for document-related operations (simplified)
 */
@Dao
interface DocumentDao {
    @Query("SELECT COUNT(*) as totalDocs, SUM(page_count) as totalPages, COUNT(*) as totalChunks FROM documents")
    suspend fun getKnowledgeStats(): KnowledgeStats
    
    @Query("SELECT id, name, page_count FROM documents ORDER BY name ASC")
    suspend fun getAllDocuments(): List<DocumentInfo>
}

/**
 * Repository interface for document operations
 */
interface DocumentRepository {
    suspend fun getKnowledgeStats(): KnowledgeStats
    suspend fun getAllDocuments(): List<DocumentInfo>
}

/**
 * Repository implementation (mock/stub)
 */
class DocumentRepositoryImpl(
    private val documentDao: DocumentDao
) : DocumentRepository {
    
    override suspend fun getKnowledgeStats(): KnowledgeStats {
        return documentDao.getKnowledgeStats()
    }
    
    override suspend fun getAllDocuments(): List<DocumentInfo> {
        return documentDao.getAllDocuments()
    }
}