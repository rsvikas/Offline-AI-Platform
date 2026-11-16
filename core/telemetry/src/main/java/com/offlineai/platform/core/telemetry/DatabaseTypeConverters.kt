package com.offlineai.platform.core.telemetry

import androidx.room.TypeConverter
import java.util.Date

class DatabaseTypeConverters {
    @TypeConverter
    fun fromTimestamp(value: Long?): Date? {
        return value?.let { Date(it) }
    }

    @TypeConverter
    fun dateToTimestamp(date: Date?): Long? {
        return date?.time
    }
}