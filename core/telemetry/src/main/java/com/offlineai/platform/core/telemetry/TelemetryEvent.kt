package com.offlineai.platform.core.telemetry

import androidx.room.Entity
import androidx.room.PrimaryKey
import java.util.Date

/**
 * Telemetry event data class for logging
 */
@Entity(tableName = "telemetry_events")
data class TelemetryEvent(
    @PrimaryKey(autoGenerate = true)
    val id: Long = 0,
    val eventType: String,
    val timestamp: Long = Date().time,
    val data: String, // JSON serialized payload
    val deviceId: String
)