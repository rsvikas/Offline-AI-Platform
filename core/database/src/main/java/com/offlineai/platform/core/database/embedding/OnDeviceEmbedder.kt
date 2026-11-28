package com.offlineai.platform.core.database.embedding

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import android.os.SystemClock
import android.util.Log
import dagger.hilt.android.qualifiers.ApplicationContext
import java.nio.LongBuffer
import javax.inject.Inject
import kotlin.math.sqrt

/**
 * Runs all-MiniLM-L6-v2 fully on-device with ONNX Runtime and produces the
 * same 384-dimensional L2-normalized embeddings the Python builder
 * (sentence-transformers/all-MiniLM-L6-v2) stored in the embeddings table.
 *
 * Required asset files (produced by download_model.py):
 *   - models/model.onnx   fp32 ONNX export of all-MiniLM-L6-v2 (~86 MB)
 *   - models/vocab.txt    BERT WordPiece vocabulary (~30k tokens)
 *
 * Until those files are bundled, [embed] returns null and vector search
 * degrades gracefully to keyword-only results (the app never crashes).
 */
class OnDeviceEmbedder @Inject constructor(
    @ApplicationContext private val context: Context,
) {
    companion object {
        private const val TAG = "OnDeviceEmbedder"
        private const val DIAG = "DiagLog"
        private const val MODEL_ASSET = "models/model.onnx"
        private const val VOCAB_ASSET = "models/vocab.txt"
        private const val MAX_SEQ_LEN = 256 // sentence-transformers max_seq_length for MiniLM-L6
        private const val INTRA_OP_THREADS = 2
    }

    private val lock = Any()

    @Volatile private var session: OrtSession? = null
    @Volatile private var tokenizer: WordPieceTokenizer? = null
    @Volatile private var triedLoad = false

    /** True once the model + vocabulary are bundled and the session is ready. */
    fun isAvailable(): Boolean = ensureLoaded() != null

    /**
     * Converts [text] into a 384-dim L2-normalized float vector.
     * Returns null when the ONNX model/vocabulary are not bundled yet or
     * inference fails — callers must treat null as "semantic search unavailable".
     */
    fun embed(text: String): FloatArray? {
        val diagStart = SystemClock.elapsedRealtime()
        val ortSession = ensureLoaded()
        val diagAfterLoad = SystemClock.elapsedRealtime()
        if (ortSession == null) {
            Log.d(DIAG, "embed[skip] model/vocab unavailable (chars=${text.length})")
            return null
        }
        val wordPieceTokenizer = tokenizer ?: return null
        val encoding = wordPieceTokenizer.encode(text)
        val diagAfterTokenize = SystemClock.elapsedRealtime()
        val vector = try {
            val env = OrtEnvironment.getEnvironment()
            val shape = longArrayOf(1, encoding.inputIds.size.toLong())
            OnnxTensor.createTensor(env, longBufferOf(encoding.inputIds), shape).use { idsTensor ->
                OnnxTensor.createTensor(env, longBufferOf(encoding.attentionMask), shape).use { maskTensor ->
                    val inputs = HashMap<String, OnnxTensor>()
                    inputs["input_ids"] = idsTensor
                    inputs["attention_mask"] = maskTensor
                    // token_type_ids exists in some exports; feed it only when present
                    val wantsTypeIds = ortSession.inputNames.any { it.equals("token_type_ids", true) }
                    if (wantsTypeIds) {
                        OnnxTensor.createTensor(env, LongBuffer.wrap(LongArray(encoding.inputIds.size)), shape)
                            .use { typeTensor ->
                                inputs["token_type_ids"] = typeTensor
                                runAndPool(ortSession, inputs, encoding.attentionMask)
                            }
                    } else {
                        runAndPool(ortSession, inputs, encoding.attentionMask)
                    }
                }
            }
        } catch (t: Throwable) {
            Log.w(TAG, "embedding failed: ${t.javaClass.simpleName}: ${t.message}")
            Log.d(
                DIAG,
                "embed[result] failed chars=${text.length} tokens=${encoding.inputIds.size} total=${SystemClock.elapsedRealtime() - diagStart}ms"
            )
            null
        }
        if (vector != null) {
            val diagDone = SystemClock.elapsedRealtime()
            Log.i(TAG, "embedded ${encoding.inputIds.size} tokens -> ${vector.size}-dim vector")
            Log.d(
                DIAG,
                "embed[stage] load=${diagAfterLoad - diagStart}ms tokenize=${diagAfterTokenize - diagAfterLoad}ms inference=${diagDone - diagAfterTokenize}ms total=${diagDone - diagStart}ms"
            )
            Log.d(
                DIAG,
                "embed[result] chars=${text.length} tokens=${encoding.inputIds.size} dims=${vector.size} unavailable=false"
            )
        }
        return vector
    }

    private fun longBufferOf(values: IntArray): LongBuffer =
        LongBuffer.wrap(LongArray(values.size) { values[it].toLong() })

/** Runs the session and turns the output into one pooled, normalized vector. */
    private fun runAndPool(
        ortSession: OrtSession,
        inputs: Map<String, OnnxTensor>,
        attentionMask: IntArray,
    ): FloatArray? {
        ortSession.run(inputs).use { result ->
            val outputName = ortSession.outputNames.firstOrNull() ?: return null
            val value = result.get(0).value ?: return null
            val outerArray = value as? Array<Any>
            val firstElement = outerArray?.firstOrNull()
            val innerArray = firstElement as? Array<Any>
            return when {
                // token-level output [batch][seq][hidden] -> masked mean pooling + normalize
                outerArray != null && innerArray != null -> {
                    @Suppress("UNCHECKED_CAST")
                    val tokenVectors = value as Array<Array<FloatArray>>
                    meanPool(tokenVectors[0], attentionMask)
                }
                // sentence-level output [batch][hidden] -> normalize only
                outerArray != null && firstElement is FloatArray -> {
                    @Suppress("UNCHECKED_CAST")
                    val pooled = value as Array<FloatArray>
                    normalize(pooled[0])
                }
                else -> {
                    Log.w(TAG, "unexpected ONNX output shape; cannot pool")
                    null
                }
            }
        }
    }

    /** Sentence-transformers pooling: masked mean over tokens, then L2-normalize. */
    private fun meanPool(tokenVectors: Array<FloatArray>, mask: IntArray): FloatArray {
        val dim = tokenVectors.first().size
        val sum = FloatArray(dim)
        var maskSum = 0f
        tokenVectors.forEachIndexed { t, vector ->
            if (t < mask.size && mask[t] == 1) {
                for (d in 0 until dim) sum[d] += vector[d]
                maskSum += 1f
            }
        }
        if (maskSum == 0f) return FloatArray(dim)
        for (d in 0 until dim) sum[d] /= maskSum
        return normalize(sum)
    }

    private fun normalize(vector: FloatArray): FloatArray {
        var norm = 0f
        for (v in vector) norm += v * v
        norm = sqrt(norm)
        if (norm == 0f) return vector
        for (i in vector.indices) vector[i] /= norm
        return vector
    }

    /** Lazily loads vocab + model once; remembers failure so we never retry-spin. */
    private fun ensureLoaded(): OrtSession? {
        session?.let { return it }
        synchronized(lock) {
            session?.let { return it }
            if (triedLoad) return null
            triedLoad = true
            try {
                val vocab = context.assets.open(VOCAB_ASSET).bufferedReader()
                    .readLines()
                    .filter { it.isNotBlank() }
                    .mapIndexed { index, token -> token.trim() to index }
                    .toMap()
                tokenizer = WordPieceTokenizer(vocab, MAX_SEQ_LEN)

                val modelBytes = context.assets.open(MODEL_ASSET).readBytes()
                val options = OrtSession.SessionOptions()
                    .apply { setIntraOpNumThreads(INTRA_OP_THREADS) }
                session = OrtEnvironment.getEnvironment().createSession(modelBytes, options)
                Log.i(TAG, "ONNX model loaded (${modelBytes.size / (1024 * 1024)} MB)")
            } catch (t: Throwable) {
                Log.i(TAG, "vector search unavailable: ${t.javaClass.simpleName}: ${t.message} " +
                    "(model/vocab not bundled in assets/models yet?)")
                tokenizer = null
                session = null
            }
            return session
        }
    }
}

