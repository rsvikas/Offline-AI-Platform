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
}