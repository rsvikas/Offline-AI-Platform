package com.offlineai.platform.core.model.manager

import android.app.ActivityManager
import android.content.Context
import com.offlineai.platform.core.document.engine.models.ModelSpec

/**
 * Model manager for selecting appropriate LLM models based on device capabilities
 */
class ModelManager(private val context: Context) {
    
    companion object {
        // Model specifications based on RAM availability
        val LOW_RAM_MODELS = listOf(
            ModelSpec("gemma2-2b-it.Q4_K_M.gguf", 1500000000L, "Gemma 2 2B Instruct"),
            ModelSpec("smollm2-1.7b.Q4_K_M.gguf", 1700000000L, "SmolLM2 1.7B")
        )
        
        val MEDIUM_RAM_MODELS = listOf(
            ModelSpec("llama3.2-3b-instruct.Q4_K_M.gguf", 3000000000L, "Llama 3.2 3B Instruct")
        )
        
        const val MIN_RAM_LOW = 4L * 1024L * 1024L * 1024L // 4 GB in bytes
        const val MIN_RAM_MEDIUM = 6L * 1024L * 1024L * 1024L // 6 GB in bytes
    }
    
    /**
     * Determine the best model for the device based on available RAM
     */
    fun selectBestModel(): ModelSpec {
        val availableMemory = getAvailableMemory()
        
        return when {
            availableMemory >= MIN_RAM_MEDIUM -> {
                // Use medium RAM models (3B parameter models)
                MEDIUM_RAM_MODELS.firstOrNull() ?: LOW_RAM_MODELS.first()
            }
            availableMemory >= MIN_RAM_LOW -> {
                // Use low RAM models (1.5B - 2B parameter models)
                LOW_RAM_MODELS.firstOrNull() ?: MEDIUM_RAM_MODELS.firstOrNull() ?: LOW_RAM_MODELS[0]
            }
            else -> {
                // Fallback to lowest spec model
                LOW_RAM_MODELS.firstOrNull() ?: MEDIUM_RAM_MODELS.firstOrNull() ?: LOW_RAM_MODELS[0]
            }
        }
    }
    
    /**
     * Get available RAM on the device in bytes
     */
    private fun getAvailableMemory(): Long {
        val activityManager = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val memoryInfo = ActivityManager.MemoryInfo()
        activityManager.getMemoryInfo(memoryInfo)
        return memoryInfo.availMem
    }
    
    /**
     * Check if the given model can run on this device
     */
    fun canRunModel(model: ModelSpec): Boolean {
        val availableMemory = getAvailableMemory()
        return availableMemory >= model.requiredMemory
    }
}