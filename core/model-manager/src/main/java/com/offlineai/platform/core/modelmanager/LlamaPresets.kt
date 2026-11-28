package com.offlineai.platform.core.modelmanager

/**
 * Hardware-tiered llama.cpp catalog: which GGUF to download for a device's RAM,
 * which sampler its publisher recommends, and the load-time budget to run it.
 *
 * Everything here maps onto parameters `LlamaBridge` really executes - nothing is
 * exposed that the bridge would silently ignore:
 *
 *  - `LlamaBridge.initGenerateModel(modelPath)` loads the GGUF.
 *  - `LlamaBridge.updateGenerateParams(...)` is the only entry point for decoding
 *    settings and accepts exactly `temperature, maxTokens, topP, topK,
 *    repeatPenalty, contextLength, numThreads, useMmap, flashAttention,
 *    batchSize, gpuLayers` (verified against com.llamatik:library-android:1.10.1).
 *    There is no `seed`, `minP`, `topA`, `nCtx` or `nBatch` in the bridge, so this
 *    catalog does not pretend to offer them: [LlamaRuntime] uses the bridge's own
 *    field names and notes the llama.cpp equivalent where it differs.
 *  - `LlamaBridge.shutdown()` frees the native model/context (the AAR exposes no
 *    `llama_free` wrapper) - the engine calls it when it unloads.
 */

/** Publisher-recommended sampler settings; all four map 1:1 onto LlamaBridge. */
data class LlamaSampler(
    val temperature: Float,
    val topP: Float,
    val topK: Int,
    val repeatPenalty: Float,
)

/** One downloadable GGUF: the exact Hugging Face repo + file name to fetch. */
data class LlamaModel(
    val repo: String,
    val fileName: String,
    val quantization: String,
    val approxSizeMb: Int,
    val sampler: LlamaSampler,
    val note: String = "",
) {
    /** Direct resolve URL - what DownloadManager fetches. */
    val url: String get() = "https://huggingface.co/$repo/resolve/main/$fileName"
}

/**
 * Load-time budget. Field names are the names `LlamaBridge.updateGenerateParams`
 * takes; the llama.cpp equivalent is noted where it differs.
 */
data class LlamaRuntime(
    val contextLength: Int,   // llama.cpp n_ctx
    val batchSize: Int,       // llama.cpp n_batch
    val numThreads: Int,      // llama.cpp n_threads
    val maxTokens: Int,       // generation cap
    val useMmap: Boolean = true,
    val flashAttention: Boolean = false,
    val gpuLayers: Int = 0,   // llama.cpp n_gpu_layers
)

/**
 * Everything one RAM tier needs: the model to download by default, the curated
 * alternatives, and the runtime budget for that much memory.
 */
data class LlamaPreset(
    val tier: String,
    val totalRamBytes: Long,
    val defaultModel: LlamaModel,
    val alternatives: List<LlamaModel>,
    val runtime: LlamaRuntime,
    /**
     * Sampler applied instead of the loaded model's publisher profile. Left null
     * for every tier (publisher profile wins); assign [LlamaPresets.DETERMINISTIC_RAG]
     * to force greedy decoding.
     */
    val samplerOverride: LlamaSampler? = null,
) {
    /** Default model first, then the alternatives. */
    val models: List<LlamaModel> get() = listOf(defaultModel) + alternatives

    /** Sampler to apply for [fileName], which may be any model of this tier. */
    fun samplerFor(fileName: String): LlamaSampler =
        samplerOverride
            ?: models.firstOrNull { it.fileName == fileName }?.sampler
            ?: defaultModel.sampler
}

object LlamaPresets {

    /**
     * Below this much total RAM the app never loads an LLM: it answers from the
     * retrieval-only Search & Cite path, and [forTotalRam] returns null.
     */
    const val MIN_RAM_FOR_LLM_BYTES = 4L * 1024 * 1024 * 1024

    /**
     * com.llamatik:library-android:1.10.1 packages libggml-base/cpu/llama (+ omp,
     * whisper) and no libggml_vulkan.so, so Vulkan offload cannot work today: every
     * tier keeps [LlamaRuntime.gpuLayers] at 0 and the engine forces 0 while this
     * is false. Only flip it (plus a tier's gpuLayers) once a Vulkan build of the
     * native libraries is actually packaged.
     */
    const val VULKAN_PACKAGED = false

    // ---------------- publisher-verified samplers ----------------

    /** Qwen3 / Qwen2.5 */
    val QWEN = LlamaSampler(temperature = 0.6f, topP = 0.95f, topK = 20, repeatPenalty = 1.1f)

    /** Gemma 2 / Gemma 3 */
    val GEMMA = LlamaSampler(temperature = 1.0f, topP = 0.95f, topK = 64, repeatPenalty = 1.0f)

    /** Llama 3.1 / 3.2 */
    val LLAMA_3 = LlamaSampler(temperature = 0.6f, topP = 0.9f, topK = 40, repeatPenalty = 1.1f)

    /** Phi-4-mini (and the Phi-3 family it replaces) */
    val PHI = LlamaSampler(temperature = 0.7f, topP = 0.9f, topK = 40, repeatPenalty = 1.05f)

    /** SmolLM2 / SmolLM3 */
    val SMOLLM = LlamaSampler(temperature = 0.7f, topP = 0.95f, topK = 50, repeatPenalty = 1.2f)

    /** Mistral / Mistral-Nemo */
    val MISTRAL = LlamaSampler(temperature = 0.7f, topP = 1.0f, topK = 40, repeatPenalty = 1.1f)

    /**
     * Deterministic RAG override: greedy decode, so identical context always yields
     * the identical grounded answer. Assign it to a preset's
     * [LlamaPreset.samplerOverride] when citation-strict output matters more than
     * the publisher's sampling defaults.
     */
    val DETERMINISTIC_RAG =
        LlamaSampler(temperature = 0.0f, topP = 1.0f, topK = 1, repeatPenalty = 1.05f)

    // ------------- curated models (repo + file names verified on the Hub) -------------

    private val QWEN25_1_5B = LlamaModel(
        repo = "Qwen/Qwen2.5-1.5B-Instruct-GGUF",
        fileName = "qwen2.5-1.5b-instruct-q4_k_m.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 1066,
        sampler = QWEN,
    )
    private val TINYLLAMA_1_1B_Q3 = LlamaModel(
        repo = "TheBloke/TinyLlama-1.1B-Chat-v1.0-GGUF",
        fileName = "tinyllama-1.1b-chat-v1.0.Q3_K_M.gguf",
        quantization = "Q3_K_M",
        approxSizeMb = 525,
        sampler = LLAMA_3,
        note = "Q3_K_M instead of Q4_K_M: the only quant that fits a 4 GB budget",
    )
    private val LLAMA_3_2_1B = LlamaModel(
        repo = "bartowski/Llama-3.2-1B-Instruct-GGUF",
        fileName = "Llama-3.2-1B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 770,
        sampler = LLAMA_3,
    )
    private val SMOLLM2_1_7B = LlamaModel(
        repo = "bartowski/SmolLM2-1.7B-Instruct-GGUF",
        fileName = "SmolLM2-1.7B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 1007,
        sampler = SMOLLM,
    )
    private val LLAMA_3_2_3B = LlamaModel(
        repo = "lmstudio-community/Llama-3.2-3B-Instruct-GGUF",
        fileName = "Llama-3.2-3B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 1926,
        sampler = LLAMA_3,
    )
    private val QWEN25_3B = LlamaModel(
        repo = "bartowski/Qwen2.5-3B-Instruct-GGUF",
        fileName = "Qwen2.5-3B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 2013,
        sampler = QWEN,
    )
    private val PHI_3_MINI = LlamaModel(
        repo = "microsoft/Phi-3-mini-4k-instruct-gguf",
        fileName = "Phi-3-mini-4k-instruct-q4.gguf",
        quantization = "Q4",
        approxSizeMb = 2282,
        sampler = PHI,
    )
    private val PHI_3_5_MINI = LlamaModel(
        repo = "bartowski/Phi-3.5-mini-instruct-GGUF",
        fileName = "Phi-3.5-mini-instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 2282,
        sampler = PHI,
    )

    private val QWEN25_7B = LlamaModel(
        repo = "bartowski/Qwen2.5-7B-Instruct-GGUF",
        fileName = "Qwen2.5-7B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 4466,
        sampler = QWEN,
        note = "bartowski mirror: the official Qwen2.5-7B GGUF repo only ships split files",
    )
    private val LLAMA_3_1_8B = LlamaModel(
        repo = "bartowski/Meta-Llama-3.1-8B-Instruct-GGUF",
        fileName = "Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 4693,
        sampler = LLAMA_3,
    )
    private val MISTRAL_7B_V03 = LlamaModel(
        repo = "bartowski/Mistral-7B-Instruct-v0.3-GGUF",
        fileName = "Mistral-7B-Instruct-v0.3-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 4170,
        sampler = MISTRAL,
    )
    private val GEMMA_2_9B_Q4 = LlamaModel(
        repo = "bartowski/gemma-2-9b-it-GGUF",
        fileName = "gemma-2-9b-it-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 5760,
        sampler = GEMMA,
    )
    private val GEMMA_2_9B_Q3 = LlamaModel(
        repo = "bartowski/gemma-2-9b-it-GGUF",
        fileName = "gemma-2-9b-it-Q3_K_M.gguf",
        quantization = "Q3_K_M",
        approxSizeMb = 4680,
        sampler = GEMMA,
        note = "Q3_K_M instead of Q4_K_M: the only Gemma 2 9B quant with room to run on 12 GB",
    )
    private val QWEN25_14B = LlamaModel(
        repo = "bartowski/Qwen2.5-14B-Instruct-GGUF",
        fileName = "Qwen2.5-14B-Instruct-Q4_K_M.gguf",
        quantization = "Q4_K_M",
        approxSizeMb = 8572,
        sampler = QWEN,
    )
    private val MISTRAL_NEMO_Q3 = LlamaModel(
        repo = "bartowski/Mistral-Nemo-Instruct-2407-GGUF",
        fileName = "Mistral-Nemo-Instruct-2407-Q3_K_M.gguf",
        quantization = "Q3_K_M",
        approxSizeMb = 5802,
        sampler = MISTRAL,
        note = "Q3_K_M instead of Q4_K_M: keeps the 12B model inside a 16 GB budget",
    )

    // ---------------------------- the five RAM tiers ----------------------------

    /** 4 GB: 2K context, short answers, small core cluster. */
    val TIER_4GB = LlamaPreset(
        tier = "4GB",
        totalRamBytes = 4L * 1024 * 1024 * 1024,
        defaultModel = QWEN25_1_5B,
        alternatives = listOf(TINYLLAMA_1_1B_Q3, LLAMA_3_2_1B, SMOLLM2_1_7B),
        runtime = LlamaRuntime(contextLength = 2048, batchSize = 256, numThreads = 4, maxTokens = 256),
    )

    /** 6 GB: 3K context, 3B-class models. */
    val TIER_6GB = LlamaPreset(
        tier = "6GB",
        totalRamBytes = 6L * 1024 * 1024 * 1024,
        defaultModel = LLAMA_3_2_3B,
        alternatives = listOf(QWEN25_3B, PHI_3_5_MINI, PHI_3_MINI, SMOLLM2_1_7B),
        runtime = LlamaRuntime(contextLength = 3072, batchSize = 384, numThreads = 6, maxTokens = 384),
    )

    /** 8 GB: 4K context, 7-8B Q4_K_M models. */
    val TIER_8GB = LlamaPreset(
        tier = "8GB",
        totalRamBytes = 8L * 1024 * 1024 * 1024,
        defaultModel = QWEN25_7B,
        alternatives = listOf(LLAMA_3_1_8B, MISTRAL_7B_V03, LLAMA_3_2_3B),
        runtime = LlamaRuntime(contextLength = 4096, batchSize = 512, numThreads = 8, maxTokens = 512),
    )

    /** 12 GB: 4K context, Gemma 2 9B (Q3_K_M variant for memory-starved devices). */
    val TIER_12GB = LlamaPreset(
        tier = "12GB",
        totalRamBytes = 12L * 1024 * 1024 * 1024,
        defaultModel = GEMMA_2_9B_Q4,
        alternatives = listOf(GEMMA_2_9B_Q3, QWEN25_7B, LLAMA_3_1_8B),
        runtime = LlamaRuntime(contextLength = 4096, batchSize = 512, numThreads = 8, maxTokens = 512),
    )

    /** 16 GB: 8K context, 14B Q4_K_M default with Mistral-Nemo 12B Q3_K_M as an option. */
    val TIER_16GB = LlamaPreset(
        tier = "16GB",
        totalRamBytes = 16L * 1024 * 1024 * 1024,
        defaultModel = QWEN25_14B,
        alternatives = listOf(MISTRAL_NEMO_Q3, GEMMA_2_9B_Q4, LLAMA_3_1_8B),
        runtime = LlamaRuntime(contextLength = 8192, batchSize = 512, numThreads = 8, maxTokens = 512),
    )

    /** Tiers ordered by RAM requirement. */
    val ALL: List<LlamaPreset> = listOf(TIER_4GB, TIER_6GB, TIER_8GB, TIER_12GB, TIER_16GB)

    /**
     * Highest tier [totalRamBytes] can hold, or null below [MIN_RAM_FOR_LLM_BYTES]
     * (retrieval-only Search & Cite: no download, no load).
     *
     * Total RAM picks the tier because it is the stable metric; [availableRamBytes]
     * only demotes one step when less than half of that tier's own budget is free
     * right now, because a low-memory kill mid-generation is worse than a smaller
     * model.
     */
    fun forTotalRam(totalRamBytes: Long, availableRamBytes: Long = totalRamBytes): LlamaPreset? {
        if (totalRamBytes < MIN_RAM_FOR_LLM_BYTES) return null
        val byTotal = ALL.last { totalRamBytes >= it.totalRamBytes }
        if (availableRamBytes >= byTotal.totalRamBytes / 2) return byTotal
        val index = ALL.indexOf(byTotal)
        return if (index > 0) ALL[index - 1] else byTotal
    }

    /** Lookup by tier label ("4GB".."16GB"), for UI/tests. */
    fun forTier(tier: String): LlamaPreset? =
        ALL.firstOrNull { it.tier.equals(tier, ignoreCase = true) }


}

