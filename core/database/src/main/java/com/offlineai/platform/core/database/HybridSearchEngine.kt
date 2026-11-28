package com.offlineai.platform.core.database

import android.os.SystemClock
import android.util.Log
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import javax.inject.Inject
import javax.inject.Singleton

private const val TAG = "HybridSearch"
private const val DIAG = "DiagLog"

@Singleton
class HybridSearchEngine @Inject constructor(
    private val documentRepository: DocumentRepository
) {

    /**
     * Combines keyword and semantic search results using Reciprocal Rank Fusion (RRF).
     * Enforces per-page and per-document limits and top candidate window limits.
     */
    fun fuseResults(
        keywordResults: List<DocumentChunk>,
        semanticResults: List<DocumentChunk>,
        limit: Int = MAX_CONTEXT_CHUNKS
    ): List<DocumentChunk> {
        val diagStart = SystemClock.elapsedRealtime()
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

        val diagAfterKeyword = SystemClock.elapsedRealtime()
        // Process semantic results with RRF ranking
        semanticResults.forEachIndexed { index, chunk ->
            val score = calculateSemanticScore(index + 1)
            fusedMap.getOrPut(chunk.id) {
                FusedResult(chunk = chunk, keywordScore = 0f, semanticScore = 0f)
            }.semanticScore = score
        }

        val diagAfterSemantic = SystemClock.elapsedRealtime()
        // Compute final RRF scores, then apply per-page and per-document diversity
        // while keeping the fused score order intact.
        val pageCounts = mutableMapOf<Pair<String, Int>, Int>()
        val docCountMap = mutableMapOf<String, Int>()
        val selected = ArrayList<DocumentChunk>(minOf(limit, fusedMap.size))
        for (fusedResult in fusedMap.values.sortedByDescending { it.calculateFinalScore() }) {
            if (selected.size >= limit) break
            val chunk = fusedResult.chunk
            val pageKey = chunk.documentName to chunk.pageNumber
            if (pageCounts.getOrDefault(pageKey, 0) >= MAX_CHUNKS_PER_PAGE) continue
            if (docCountMap.getOrDefault(chunk.documentName, 0) >= MAX_CHUNKS_PER_DOCUMENT) continue
            pageCounts[pageKey] = pageCounts.getOrDefault(pageKey, 0) + 1
            docCountMap[chunk.documentName] = docCountMap.getOrDefault(chunk.documentName, 0) + 1
            selected.add(chunk)
        }
        val diagDone = SystemClock.elapsedRealtime()
        Log.d(
            DIAG,
            "fuse[stage] keywordRrf=${diagAfterKeyword - diagStart}ms semanticRrf=${diagAfterSemantic - diagAfterKeyword}ms select=${diagDone - diagAfterSemantic}ms total=${diagDone - diagStart}ms"
        )
        Log.d(
            DIAG,
            "fuse[result] keywordHits=${keywordResults.size} semanticHits=${semanticResults.size} fused=${fusedMap.size} selected=${selected.size} limit=$limit"
        )
        selected.forEachIndexed { index, chunk ->
            Log.d(
                DIAG,
                "fuse[$index] ${chunk.documentName} p${chunk.pageNumber} ${chunk.content.length}c :: ${preview(chunk.content)}"
            )
        }
        return selected
    }

    /** Single-line, whitespace-collapsed preview of [content] for DiagLog output. */
    private fun preview(content: String, maxChars: Int = 160): String {
        val flat = content.replace(Regex("\\s+"), " ").trim()
        return if (flat.length <= maxChars) flat else flat.take(maxChars) + "..."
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
        private const val MAX_CHUNKS_PER_PAGE = 1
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