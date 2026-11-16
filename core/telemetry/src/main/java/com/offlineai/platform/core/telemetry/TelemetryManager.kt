package com.offlineai.platform.core.telemetry

import android.content.Context
import android.provider.Settings
import androidx.room.Room
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.util.UUID
import kotlin.coroutines.resume
import kotlin.coroutines.suspendCoroutine

/**
 * Telemetry manager for collecting and syncing usage data
 */
class TelemetryManager(private val context: Context) {
    
    companion object {
        private const val DEVICE_ID_PREF = "telemetry_device_id"
        private const val BATCH_SIZE = 50
    }
    
    private val telemetryDatabase by lazy {
        Room.databaseBuilder(
            context,
            TelemetryDatabase::class.java,
            "telemetry.db"
        ).build()
    }
    
    /**
     * Get or generate a persistent anonymous device ID
     */
    suspend fun getDeviceId(): String = suspendCoroutine { continuation ->
        val prefs = context.getSharedPreferences("telemetry", Context.MODE_PRIVATE)
        val deviceId = prefs.getString(DEVICE_ID_PREF, null)
        
        if (deviceId != null) {
            continuation.resume(deviceId)
        } else {
            val newDeviceId = UUID.randomUUID().toString()
            prefs.edit().putString(DEVICE_ID_PREF, newDeviceId).apply()
            continuation.resume(newDeviceId)
        }
    }
    
    /**
     * Log an event to the local telemetry database
     */
    suspend fun logEvent(eventType: String, data: String = "") {
        val deviceId = getDeviceId()
        val event = TelemetryEvent(
            eventType = eventType,
            data = data,
            deviceId = deviceId
        )
        
        CoroutineScope(Dispatchers.IO).launch {
            telemetryDatabase.telemetryDao().insertEvent(event)
        }
    }
    
    /**
     * Get recent events for syncing
     */
    suspend fun getRecentEvents(): List<TelemetryEvent> {
        return telemetryDatabase.telemetryDao().getLatestEvents(BATCH_SIZE)
    }
    
    /**
     * Clear old events to prevent database bloat
     */
    suspend fun cleanOldEvents() {
        val eventCount = telemetryDatabase.telemetryDao().getEventCount()
        if (eventCount > BATCH_SIZE * 2) {
            telemetryDatabase.telemetryDao().deleteOldEvents(eventCount - BATCH_SIZE)
        }
    }
}