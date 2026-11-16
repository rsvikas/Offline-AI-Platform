package com.offlineai.platform.core.modelmanager

import android.app.ActivityManager
import android.content.Context
import android.util.Log
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject

/**
 * Hardware-aware model manager that selects appropriate LLM models based on device RAM
 */
interface HardwareAwareModelManager {
    /**
     * Get the recommended model for current hardware
     */
    fun getRecommendedModel(): String
    
    /**
     * Get available RAM on the device in bytes
     */
    fun getAvailableRamBytes(): Long
    
    /**
     * Load the selected model (placeholder for future implementation)
     */
    fun loadModel(context: Context, modelPath: String)
}

/**
 * Implementation of HardwareAwareModelManager that selects models based on device RAM
 */
class HardwareAwareModelManagerImpl @Inject constructor(
    @ApplicationContext private val context: Context
) : HardwareAwareModelManager {
    
    companion object {
        private const val TAG = "HardwareAwareModelManager"
        private const val BUDGET_RAM_THRESHOLD = 5L * 1024 * 1024 * 1024 // 5 GB in bytes
        private const val BUDGET_MODEL = "SmolLM2-1.7B-Instruct-Q4_K_M.gguf"
        private const val MID_FLAGSHIP_MODEL = "Llama-3.2-3B-Instruct-Q4_K_M.gguf"
    }
    
    override fun getRecommendedModel(): String {
        val availableRam = getAvailableRamBytes()
        val model = if (availableRam >= BUDGET_RAM_THRESHOLD) {
            MID_FLAGSHIP_MODEL
        } else {
            BUDGET_MODEL
        }
        
        Log.d(TAG, "Recommended model for ${availableRam / (1024 * 1024)} MB RAM: $model")
        return model
    }
    
    override fun getAvailableRamBytes(): Long {
        val activityManager = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val memoryInfo = ActivityManager.MemoryInfo()
        activityManager.getMemoryInfo(memoryInfo)
        return memoryInfo.availMem
    }
    
    override fun loadModel(context: Context, modelPath: String) {
        val availableRam = getAvailableRamBytes()
        val modelName = getRecommendedModel()
        Log.d(TAG, "Loading model $modelName for $availableRam bytes of RAM")
        // Placeholder for model loading logic - will connect to NativeLlmEngine in future
    }
}