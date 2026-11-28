package com.offlineai.platform.llm

import android.content.ComponentCallbacks2
import android.os.SystemClock
import android.util.Log
import com.llamatik.library.platform.GenStream
import com.llamatik.library.platform.LlamaBridge
import com.offlineai.platform.core.modelmanager.LlamaPresets
import com.offlineai.platform.core.modelmanager.LlamaSampler
import com.offlineai.platform.core.modelmanager.ModelManager
import java.io.File
import javax.inject.Inject

/**
 * llama.cpp-backed [LlmEngine] using the prebuilt com.llamatik:core AAR
 * (the native binaries ship inside the artifact - no CMake in this project).
 *
 * Decoding settings are not hardcoded here: the active [com.offlineai.platform.core.modelmanager.LlamaPreset]
 * comes from [ModelManager] (tiered by device RAM) and every value handed to
 * [LlamaBridge.updateGenerateParams] is one of the eleven parameters that call
 * actually accepts.
 */
class LlamaCppEngine @Inject constructor(
    private val modelManager: ModelManager,
) : LlmEngine {

    companion object {
        private const val TAG = "LlmEngine"
        private const val DIAG = "DiagLog"

        /** Prefix of the unload reason used by [onMemoryTrim]; also a stop reason. */
        private const val MEMORY_TRIM_REASON = "memory trim"
    }

    private val lock = Any()
    private var initializedForPath: String? = null

    /** Diagnostics: runtime values applied by the last successful model load. */
    @Volatile
    private var loadedContextLength = 0

    @Volatile
    private var loadedMaxTokens = 0

    /** Diagnostics: true when the most recent unload was caused by a memory trim. */
    @Volatile
    private var unloadedByTrim = false

    /** Diagnostics: stop reason of the most recent generate() call. See [LlmEngine]. */
    @Volatile
    override var lastStopReason: String = LlmEngine.STOP_NOT_RUN
        private set

    /** Diagnostics: non-empty pieces emitted by the most recent generate() call. */
    @Volatile
    override var lastEmittedPieces: Int = 0
        private set

    /** Diagnostics: error message reported by the most recent generate() call. */
    @Volatile
    override var lastError: String? = null
        private set

    /**
     * Optional sampler override. Null (the default) uses the loaded model's
     * publisher-verified profile from [LlamaPresets]; assign
     * [LlamaPresets.DETERMINISTIC_RAG] to force greedy decoding.
     */
    @Volatile
    var samplerOverride: LlamaSampler? = null

    init {
        // The engine owns the native handle, so it decides which trims mean
        // "release the model"; ModelManager only forwards the callback.
        modelManager.setMemoryTrimListener { level -> onMemoryTrim(level) }
    }

    override fun isModelReady(): Boolean = modelManager.getReadyModelFile() != null

    override fun generate(prompt: String, callback: (String) -> Unit) {
        val modelFile = modelManager.getReadyModelFile()
        if (modelFile == null) {
            // Requirement: never crash while the model is still downloading.
            Log.w(TAG, "generate() skipped - model still downloading or not downloaded yet")
            lastStopReason = LlmEngine.STOP_ERROR
            lastError = "model not ready"
            lastEmittedPieces = 0
            Log.d(
                DIAG,
                "stream start=false stopReason=${LlmEngine.STOP_ERROR} stopReasonSource=no-model error='model not ready'"
            )
            return
        }
        synchronized(lock) {
            try {
                if (!ensureLoaded(modelFile)) {
                    lastStopReason = LlmEngine.STOP_ERROR
                    lastError = "model not loaded (no preset or load refused)"
                    lastEmittedPieces = 0
                    Log.d(
                        DIAG,
                        "stream start=false stopReason=${LlmEngine.STOP_ERROR} stopReasonSource=no-preset"
                    )
                    return
                }
                val diagStart = SystemClock.elapsedRealtime()
                var pieces = 0
                var firstPieceMs = -1L
                var completed = false
                var errorMessage: String? = null
                unloadedByTrim = false
                Log.d(
                    DIAG,
                    "stream start promptChars=${prompt.length} estPromptTokens=${prompt.length / 4} maxTokens=$loadedMaxTokens contextLength=$loadedContextLength"
                )
                Log.i(TAG, "inference test started: '$prompt'")
                LlamaBridge.generateStream(prompt, object : GenStream {
                    override fun onDelta(text: String) {
                        Log.d(TAG, "llm token: $text") // basic log output for inference testing
                        if (text.isNotEmpty()) {
                            if (firstPieceMs < 0L) {
                                firstPieceMs = SystemClock.elapsedRealtime() - diagStart
                            }
                            pieces++
                        }
                        callback(text)
                    }
                    override fun onComplete() {
                        completed = true
                        Log.i(TAG, "generation complete")
                    }
                    override fun onError(message: String) {
                        errorMessage = message
                        Log.e(TAG, "generation error: $message")
                    }
                })
                val diagMs = SystemClock.elapsedRealtime() - diagStart
                lastEmittedPieces = pieces
                lastError = errorMessage
                lastStopReason = when {
                    errorMessage != null -> LlmEngine.STOP_ERROR
                    pieces == 0 -> if (unloadedByTrim) LlmEngine.STOP_MEMORY_TRIM else LlmEngine.STOP_NO_TOKENS
                    loadedMaxTokens in 1..pieces -> LlmEngine.STOP_MAX_TOKENS
                    else -> LlmEngine.STOP_EOS
                }
                Log.d(
                    DIAG,
                    "stream end stopReason=$lastStopReason stopReasonSource=${stopReasonSource(pieces, errorMessage)} pieces=$pieces durationMs=$diagMs ttftMs=$firstPieceMs completed=$completed nativeError=${errorMessage != null} maxTokens=$loadedMaxTokens"
                )
            } catch (t: Throwable) {
                lastStopReason = LlmEngine.STOP_ERROR
                lastError = t.message
                lastEmittedPieces = 0
                Log.e(TAG, "inference failed: ${t.javaClass.simpleName}: ${t.message}")
                Log.d(
                    DIAG,
                    "stream end stopReason=${LlmEngine.STOP_ERROR} stopReasonSource=exception error='${t.message}'"
                )
            }
        }
    }

    /**
     * Diagnostics only: how the stop reason was derived. GenStream reports only
     * onDelta/onComplete/onError, so EOS vs maxTokens is inferred from the number
     * of emitted pieces.
     */
    private fun stopReasonSource(pieces: Int, errorMessage: String?): String = when {
        errorMessage != null -> "native onError"
        pieces == 0 -> "zero pieces"
        loadedMaxTokens in 1..pieces -> "pieces($pieces)>=maxTokens($loadedMaxTokens) inferred"
        else -> "onComplete(pieces=$pieces<maxTokens=$loadedMaxTokens) inferred"
    }

    /**
     * Loads [modelFile] with the active tier's preset and reports whether a model is
     * ready for generation.
     *
     * Only one model is ever resident: switching files releases the current native
     * context first, and a device below the 4 GB tier never loads anything at all.
     */
    private fun ensureLoaded(modelFile: File): Boolean {
        if (initializedForPath == modelFile.absolutePath) return true

        // Never hold two models at once - free the previous context first.
        if (initializedForPath != null) {
            Log.i(TAG, "releasing previous model before switching to ${modelFile.name}")
            releaseNativeModel()
        }

        val preset = modelManager.selectPreset()
        if (preset == null) {
            Log.w(TAG, "no LLM preset for this device (< 4 GB RAM) - refusing to load")
            return false
        }
        val runtime = preset.runtime
        loadedContextLength = runtime.contextLength
        loadedMaxTokens = runtime.maxTokens
        val sampler = samplerOverride ?: preset.samplerFor(modelFile.name)
        Log.i(
            TAG,
            "loading tier=${preset.tier} ctx=${runtime.contextLength} " +
                "batch=${runtime.batchSize} threads=${runtime.numThreads} " +
                "maxTokens=${runtime.maxTokens} gpuLayers=${runtime.gpuLayers} " +
                "temp=${sampler.temperature} topP=${sampler.topP} topK=${sampler.topK} " +
                "repeatPenalty=${sampler.repeatPenalty}"
        )
        LlamaBridge.updateGenerateParams(
            temperature = sampler.temperature,
            maxTokens = runtime.maxTokens,
            topP = sampler.topP,
            topK = sampler.topK,
            repeatPenalty = sampler.repeatPenalty,
            contextLength = runtime.contextLength,
            numThreads = runtime.numThreads,
            useMmap = runtime.useMmap,
            flashAttention = runtime.flashAttention,
            batchSize = runtime.batchSize,
            // The AAR ships no libggml_vulkan.so, so offload stays off until a
            // Vulkan build of the native libraries is packaged.
            gpuLayers = if (LlamaPresets.VULKAN_PACKAGED) runtime.gpuLayers else 0,
        )
        val diagLoadStart = SystemClock.elapsedRealtime()
        val ok = LlamaBridge.initGenerateModel(modelFile.absolutePath)
        val diagLoadMs = SystemClock.elapsedRealtime() - diagLoadStart
        check(ok) { "llama.cpp could not load ${modelFile.absolutePath}" }
        initializedForPath = modelFile.absolutePath
        Log.i(TAG, "gguf model loaded: ${modelFile.absolutePath}")
        Log.d(
            DIAG,
            "preset tier=${preset.tier} model=${modelFile.name} sizeMb=${modelFile.length() / (1024 * 1024)} contextLength=${runtime.contextLength} batchSize=${runtime.batchSize} numThreads=${runtime.numThreads} maxTokens=${runtime.maxTokens} useMmap=${runtime.useMmap} flashAttention=${runtime.flashAttention} gpuLayers=${if (LlamaPresets.VULKAN_PACKAGED) runtime.gpuLayers else 0}"
        )
        Log.d(
            DIAG,
            "sampler temperature=${sampler.temperature} topP=${sampler.topP} topK=${sampler.topK} repeatPenalty=${sampler.repeatPenalty} override=${samplerOverride != null} loadMs=$diagLoadMs"
        )
        return true
    }

    /**
     * Releases the native model/context through `LlamaBridge.shutdown()` (the AAR
     * exposes no `llama_free` wrapper). Safe to call at any time; the next
     * generate() reloads lazily. An in-flight stream finishes first because
     * [generate] holds [lock].
     */
    fun unload(reason: String) {
        synchronized(lock) {
            if (initializedForPath == null) return
            val diagStart = SystemClock.elapsedRealtime()
            Log.i(TAG, "unloading native model ($reason)")
            releaseNativeModel()
            unloadedByTrim = reason.startsWith(MEMORY_TRIM_REASON)
            Log.d(DIAG, "unload reason='$reason' tookMs=${SystemClock.elapsedRealtime() - diagStart}")
        }
    }

    /** Frees the native context and forgets the loaded path. Caller holds [lock]. */
    private fun releaseNativeModel() {
        try {
            LlamaBridge.shutdown()
        } catch (t: Throwable) {
            Log.e(TAG, "native release failed: ${t.javaClass.simpleName}: ${t.message}")
        } finally {
            initializedForPath = null
        }
    }

    /**
     * Background (UI_HIDDEN) or critical trims mean the process should not keep a
     * multi-hundred-MB context resident; the next question reloads it on demand.
     */
    private fun onMemoryTrim(level: Int) {
        val shouldUnload = level == ComponentCallbacks2.TRIM_MEMORY_UI_HIDDEN ||
            level == ComponentCallbacks2.TRIM_MEMORY_RUNNING_CRITICAL ||
            level == ComponentCallbacks2.TRIM_MEMORY_COMPLETE
        if (shouldUnload) unload("$MEMORY_TRIM_REASON level $level")
    }
}