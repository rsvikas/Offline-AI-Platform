package com.offlineai.platform.llm

import android.util.Log
import com.llamatik.library.platform.GenStream
import com.llamatik.library.platform.LlamaBridge
import com.offlineai.platform.core.modelmanager.ModelManager
import java.io.File
import javax.inject.Inject

/**
 * llama.cpp-backed [LlmEngine] using the prebuilt com.llamatik:core AAR
 * (the native binaries ship inside the artifact - no CMake in this project).
 */
class LlamaCppEngine @Inject constructor(
    private val modelManager: ModelManager,
) : LlmEngine {

    companion object { private const val TAG = "LlmEngine" }

    private val lock = Any()
    private var initializedForPath: String? = null

    override fun isModelReady(): Boolean = modelManager.getReadyModelFile() != null

    override fun generate(prompt: String, callback: (String) -> Unit) {
        val modelFile = modelManager.getReadyModelFile()
        if (modelFile == null) {
            // Requirement: never crash while the model is still downloading.
            Log.w(TAG, "generate() skipped - model still downloading or not downloaded yet")
            return
        }
        synchronized(lock) {
            try {
                ensureLoaded(modelFile)
                Log.i(TAG, "inference test started: '$prompt'")
                LlamaBridge.generateStream(prompt, object : GenStream {
                    override fun onDelta(text: String) {
                        Log.d(TAG, "llm token: $text") // basic log output for inference testing
                        callback(text)
                    }
                    override fun onComplete() { Log.i(TAG, "generation complete") }
                    override fun onError(message: String) { Log.e(TAG, "generation error: $message") }
                })
            } catch (t: Throwable) {
                Log.e(TAG, "inference failed: ${t.javaClass.simpleName}: ${t.message}")
            }
        }
    }

    private fun ensureLoaded(modelFile: File) {
        if (initializedForPath == modelFile.absolutePath) return
        // Production RAG decoding settings for the 3B model: greedy/deterministic
        // output, enough length for a full ~150-word answer, and CPU generation
        // spread across the big cores.
        LlamaBridge.updateGenerateParams(
            temperature = 0.0f,
            maxTokens = 160,
            topP = 1.0f,
            topK = 1,
            repeatPenalty = 1.05f,
            contextLength = 4096,
            numThreads = 8,
            useMmap = true,
            flashAttention = false,
            batchSize = 1024,
            gpuLayers = 0
        )
        val ok = LlamaBridge.initGenerateModel(modelFile.absolutePath)
        check(ok) { "llama.cpp could not load ${modelFile.absolutePath}" }
        initializedForPath = modelFile.absolutePath
        Log.i(TAG, "gguf model loaded: ${modelFile.absolutePath}")
    }
}