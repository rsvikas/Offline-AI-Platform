package com.offlineai.platform.core.database

import androidx.room.TypeConverter
import java.util.Date

object DatabaseTypeConverters {
    @TypeConverter
    fun dateToTimestamp(date: Date): Long {
        return date.time
    }

    @TypeConverter
    fun timestampToDate(timestamp: Long): Date {
        return Date(timestamp)
    }
}