package com.offlineai.platform.core.database

import android.util.Log
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import javax.inject.Inject
import javax.inject.Singleton

private const val TAG = "HybridSearch"

@Singleton
class HybridSearchEngine @Inject constructor(
    private val documentRepository: DocumentRepository
) {

    /**
     * Combines keyword and semantic search results using Reciprocal Rank Fusion (RRF).
     * Enforces per-document limits and top candidate window limits.
     */
    fun fuseResults(
        keywordResults: List<DocumentChunk>,
        semanticResults: List<DocumentChunk>,
        limit: Int = MAX_CONTEXT_CHUNKS
    ): List<DocumentChunk> {
        val fusedMap = mutableMapOf<String, FusedResult>()

        // Process keyword results with RRF ranking
        keywordResults.forEachIndexed { index, chunk ->
            val score = calculateRrfScore(index + 1)
            fusedMap[chunk.id] = FusedResult(
                chunk = chunk,
                keywordScore = score,
                semanticScore = 0f
            )
        }

        // Process semantic results with RRF ranking
        semanticResults.forEachIndexed { index, chunk ->
            val score = calculateSemanticScore(index + 1)
            fusedMap.getOrPut(chunk.id) {
                FusedResult(chunk = chunk, keywordScore = 0f, semanticScore = 0f)
            }.semanticScore = score
        }

        val docCountMap = mutableMapOf<String, Int>()

        // Compute final RRF scores, apply MAX_CHUNKS_PER_DOCUMENT diversity, and return top results
        return fusedMap.values
            .sortedByDescending { it.calculateFinalScore() }
            .filter { fusedResult ->
                val count = docCountMap.getOrDefault(fusedResult.chunk.documentName, 0)
                if (count < MAX_CHUNKS_PER_DOCUMENT) {
                    docCountMap[fusedResult.chunk.documentName] = count + 1
                    true
                } else {
                    false
                }
            }
            .take(limit)
            .map { it.chunk }
    }

    /**
     * Conditional query expansion for weak/pronoun follow-ups.
     * Appends previous question if current query has <= 1 distinct content word.
     */
    fun prepareSearchQuery(currentQuery: String, previousQuery: String?): String {
        val contentWords = currentQuery.split("\\s+".toRegex())
            .filter { it.length > 2 && !isStopWord(it) }

        return if (contentWords.size <= 1 && !previousQuery.isNullOrEmpty()) {
            "$previousQuery$currentQuery"
        } else {
            currentQuery
        }
    }

    private fun calculateRrfScore(rank: Int): Float {
        return 1.0f / (RRF_K + rank)
    }

    private fun calculateSemanticScore(rank: Int): Float {
        return 1.0f / (RRF_K + rank)
    }

    private fun isStopWord(word: String): Boolean {
        val w = word.lowercase()
        return w in STOP_WORDS || w.length <= 2 || Regex("\\d").containsMatchIn(w)
    }

    private data class FusedResult(
        val chunk: DocumentChunk,
        var keywordScore: Float = 0f,
        var semanticScore: Float = 0f
    ) {
        fun calculateFinalScore(): Float {
            return keywordScore + semanticScore
        }
    }

    companion object {
        private const val MAX_CONTEXT_CHUNKS = 5
        private const val MAX_CHUNKS_PER_DOCUMENT = 2
        private const val RRF_K = 60

        /** FTS4 query-language operators that must never reach the MATCH argument. */
        val FTS_OPERATORS = setOf("and", "or", "not", "near")

        /** Common English + legal-question words that carry no retrieval signal. */
        val STOP_WORDS = setOf(
            "the", "and", "for", "are", "was", "were", "with", "that", "this", "from",
            "have", "has", "had", "not", "but", "you", "your", "can", "will", "shall",
            "would", "should", "could", "what", "which", "who", "whom", "whose",
            "when", "where", "why", "how", "does", "did", "into", "about", "there",
            "their", "they", "them", "its", "our", "been", "being", "than", "then",
            "also", "any", "all", "some", "such", "must", "may", "need", "needs",
            "want", "please", "tell", "give", "explain", "know", "get", "one", "two",
            "use", "used", "using", "make", "take", "see", "say", "said", "under",
            "over", "after", "before", "during", "each", "other", "same", "only",
            "very", "much"
        )
    }
}