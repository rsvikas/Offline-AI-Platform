package com.offlineai.platform.core.database.entities

import androidx.room.Entity
import androidx.room.ForeignKey
import androidx.room.Index
import androidx.room.PrimaryKey
import androidx.room.ColumnInfo

@Entity(
    tableName = "chunks",
    foreignKeys = [
        ForeignKey(
            entity = DocumentEntity::class,
            parentColumns = ["id"],
            childColumns = ["document_id"],
            onDelete = ForeignKey.CASCADE
        )
    ],
    indices = [Index(value = ["document_id"])]
)
data class ChunkEntity(
    @PrimaryKey val rowId: Long,
    val id: String,
    @ColumnInfo(name = "document_id") val documentId: String,
    @ColumnInfo(name = "document_name") val documentName: String,
    @ColumnInfo(name = "page_number") val pageNumber: Int,
    val content: String,
    @ColumnInfo(name = "token_count") val tokenCount: Int
)