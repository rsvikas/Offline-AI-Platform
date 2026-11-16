package com.offlineai.platform.core.database.dao

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import com.offlineai.platform.core.database.entities.ChatHistoryEntity
import kotlinx.coroutines.flow.Flow

@Dao
interface ChatHistoryDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insert(chat: ChatHistoryEntity)

    @Query("SELECT * FROM chat_history ORDER BY timestamp_ms DESC")
    fun getAllHistory(): Flow<List<ChatHistoryEntity>>

    @Query("SELECT * FROM chat_history WHERE date(timestamp_ms / 1000, 'unixepoch') BETWEEN date(:startDate) AND date(:endDate) ORDER BY timestamp_ms DESC")
    suspend fun getHistoryByDateRange(startDate: String, endDate: String): List<ChatHistoryEntity>

    @Query("DELETE FROM chat_history")
    suspend fun clearHistory()
}