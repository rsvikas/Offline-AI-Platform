package com.offlineai.platform.core.document.engine.llm

import kotlinx.coroutines.flow.onCompletion

import android.util.Log
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.onEach
import java.util.concurrent.TimeUnit

/**
 * Logger for LLM performance benchmarking
 */
class LlmBenchmarkLogger {
    
    companion object {
        private const val TAG = "LLM_Benchmark"
    }
    
    /**
     * Wrap a token generation flow with benchmarking
     */
    fun <T> benchmarkGeneration(
        flow: Flow<T>,
        operationName: String
    ): Flow<T> {
        val startTime = System.nanoTime()
        var firstTokenTime: Long? = null
        var totalTokens = 0
        val tokenStartTime = System.nanoTime()
        
        return flow.onEach { _ ->
            totalTokens++
            
            if (firstTokenTime == null) {
                firstTokenTime = System.nanoTime()
                val ttft = TimeUnit.NANOSECONDS.toMillis(firstTokenTime!! - startTime)
                Log.d(TAG, "$operationName - Time To First Token (TTFT): ${ttft}ms")
            }
        }.onCompletion {
            val endTime = System.nanoTime()
            val totalTimeMs = TimeUnit.NANOSECONDS.toMillis(endTime - startTime)
            
            if (firstTokenTime != null) {
                val tokenGenerationTime = TimeUnit.NANOSECONDS.toMillis(endTime - tokenStartTime)
                val tokensPerSecond = if (tokenGenerationTime > 0) {
                    (totalTokens * 1000.0 / tokenGenerationTime).toString().substringBefore(".") 
                } else "0"
                
                Log.d(TAG, "$operationName - Tokens generated: $totalTokens")
                Log.d(TAG, "$operationName - Total time: ${totalTimeMs}ms")
                Log.d(TAG, "$operationName - Tokens/sec: $tokensPerSecond")
            } else {
                Log.d(TAG, "$operationName - No tokens generated")
            }
        }
    }
    
    /**
     * Log memory usage (approximate)
     */
    fun logMemoryUsage(operationName: String) {
        val runtime = Runtime.getRuntime()
        val totalMemory = runtime.totalMemory()
        val freeMemory = runtime.freeMemory()
        val usedMemory = totalMemory - freeMemory
        
        Log.d(TAG, "$operationName - Memory usage: ${usedMemory / (1024 * 1024)} MB")
    }
}
