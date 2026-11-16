package com.offlineai.platform.core.database.entities

import androidx.room.ColumnInfo
import androidx.room.Entity
import androidx.room.PrimaryKey

@Entity(tableName = "chat_history")
data class ChatHistoryEntity(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val question: String,
    val answer: String,
    @ColumnInfo(name = "timestamp_ms") val timestampMs: Long = System.currentTimeMillis(),
    @ColumnInfo(name = "document_name") val documentName: String? = null,
    @ColumnInfo(name = "page_number") val pageNumber: Int? = null
)