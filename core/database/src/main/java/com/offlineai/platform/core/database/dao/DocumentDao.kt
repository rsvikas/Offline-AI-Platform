package com.offlineai.platform.core.database.dao

import androidx.room.Dao
import androidx.room.Query
import com.offlineai.platform.core.database.entities.DocumentEntity
import kotlinx.coroutines.flow.Flow

@Dao
interface DocumentDao {
    @Query("SELECT * FROM documents ORDER BY name")
    fun observeDocuments(): Flow<List<DocumentEntity>>
    
    @Query("SELECT COUNT(*) FROM documents")
    suspend fun getDocumentCount(): Int
}
