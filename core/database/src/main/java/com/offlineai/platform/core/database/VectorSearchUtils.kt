package com.offlineai.platform.core.database

import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.sqrt

/**
 * Utility class for vector search operations
 */
object VectorSearchUtils {

    /**
     * Computes cosine similarity between two vectors
     */
    fun cosineSimilarity(vec1: FloatArray, vec2: FloatArray): Float {
        if (vec1.size != vec2.size) {
            throw IllegalArgumentException("Vector dimensions must match")
        }

        var dot = 0f
        var sum1 = 0f
        var sum2 = 0f
        for (i in vec1.indices) {
            dot += vec1[i] * vec2[i]
            sum1 += vec1[i] * vec1[i]
            sum2 += vec2[i] * vec2[i]
        }
        val magnitude1 = sqrt(sum1)
        val magnitude2 = sqrt(sum2)

        if (magnitude1 == 0f || magnitude2 == 0f) {
            return 0f
        }

        return dot / (magnitude1 * magnitude2)
    }

    /**
     * Normalizes a vector to unit length
     */
    fun normalizeVector(vector: FloatArray): FloatArray {
        var sum = 0f
        for (v in vector) sum += v * v
        val magnitude = sqrt(sum)
        return if (magnitude > 0f) {
            FloatArray(vector.size) { vector[it] / magnitude }
        } else {
            vector
        }
    }

    /**
     * Decodes a float32 BLOB from the embeddings table into a FloatArray.
     * The Python builder wrote numpy float32 via .tobytes(), which is
     * native (little-endian) byte order on every platform we target.
     */
    fun toFloatArray(blob: ByteArray): FloatArray {
        val buffer = ByteBuffer.wrap(blob).order(ByteOrder.LITTLE_ENDIAN)
        return FloatArray(blob.size / 4) { buffer.float }
    }
}
