package com.offlineai.platform.core.telemetry

import androidx.room.*
import kotlinx.coroutines.flow.Flow

@Dao
interface TelemetryDao {
    @Query("SELECT * FROM telemetry_events WHERE timestamp > :since ORDER BY timestamp ASC")
    fun getEventsSince(since: Long): Flow<List<TelemetryEvent>>
    
    @Query("SELECT * FROM telemetry_events LIMIT :limit")
    suspend fun getLatestEvents(limit: Int): List<TelemetryEvent>
    
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertEvent(event: TelemetryEvent)
    
    @Query("DELETE FROM telemetry_events WHERE id IN (SELECT id FROM telemetry_events ORDER BY timestamp ASC LIMIT :limit)")
    suspend fun deleteOldEvents(limit: Int)
    
    @Query("DELETE FROM telemetry_events")
    suspend fun clearAllEvents()
    
    @Query("SELECT COUNT(*) FROM telemetry_events")
    suspend fun getEventCount(): Int
}