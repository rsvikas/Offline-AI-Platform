package com.offlineai.platform.llm

/**
 * Local LLM inference boundary.
 */
interface LlmEngine {
    /** True when a .gguf model file is fully downloaded and ready to load. */
    fun isModelReady(): Boolean

    /**
     * Blocking streaming generation. [callback] receives generated text pieces
     * as they are produced. Call from a background thread.
     * Safe no-op (with a log) when the model is still downloading.
     */
    fun generate(prompt: String, callback: (String) -> Unit)

    /**
     * Diagnostics only: how the most recent [generate] call ended, as one of the
     * [STOP_EOS], [STOP_MAX_TOKENS], [STOP_TIMEOUT], [STOP_ERROR],
     * [STOP_MEMORY_TRIM], [STOP_NO_TOKENS] or [STOP_NOT_RUN] values.
     *
     * `com.llamatik`'s GenStream reports no stop reason (verified against
     * library-android:1.10.1), so implementations infer it: it is never a value
     * reported by the native library itself.
     *
     * The default getters keep other engines and test doubles compiling unchanged.
     */
    val lastStopReason: String get() = STOP_NOT_RUN

    /** Diagnostics only: non-empty pieces emitted by the most recent [generate] call. */
    val lastEmittedPieces: Int get() = 0

    /** Diagnostics only: error message reported by the most recent [generate] call. */
    val lastError: String? get() = null

    companion object {
        const val STOP_EOS = "EOS"
        const val STOP_MAX_TOKENS = "maxTokens"
        const val STOP_TIMEOUT = "timeout"
        const val STOP_ERROR = "error"
        const val STOP_MEMORY_TRIM = "memory trim"
        const val STOP_NO_TOKENS = "no tokens"
        const val STOP_NOT_RUN = "not run"
    }
}