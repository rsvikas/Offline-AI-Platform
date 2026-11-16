package com.offlineai.platform.core.database

import android.util.Log
import androidx.sqlite.db.SimpleSQLiteQuery
import com.offlineai.platform.core.database.embedding.OnDeviceEmbedder
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.withContext
import javax.inject.Inject
import com.offlineai.platform.core.database.entities.ChunkEntity
import com.offlineai.platform.core.database.entities.DocumentEntity
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.Dispatchers
import com.offlineai.platform.core.database.dao.DocumentDao
import com.offlineai.platform.core.database.dao.ChunkDao
import com.offlineai.platform.core.database.dao.EmbeddingDao

private const val TAG = "HybridSearch"

interface DocumentRepository {
    fun observeDocuments(): Flow<List<DocumentEntity>>
    suspend fun getDocumentCount(): Int
    suspend fun searchKeywords(query: String, limit: Int = 5): List<DocumentChunk>
    suspend fun searchSemantic(query: String, limit: Int = 10): List<DocumentChunk>
    suspend fun searchHybrid(query: String, limit: Int = 5): List<DocumentChunk>
}

class DocumentRepositoryImpl @Inject constructor(
    private val documentDao: DocumentDao,
    private val chunkDao: ChunkDao,
    private val embeddingDao: EmbeddingDao,
    private val embedder: OnDeviceEmbedder,
    private val ioDispatcher: CoroutineDispatcher = Dispatchers.IO
) : DocumentRepository {

    override fun observeDocuments() = documentDao.observeDocuments()

    override suspend fun getDocumentCount() = documentDao.getDocumentCount()

    private companion object {
        const val MIN_TERM_LENGTH = 4
        const val MAX_QUERY_TERMS = 8
        const val CANDIDATE_LIMIT = 600
        const val MIN_SCORE = 1f
        const val MAX_CHUNKS_PER_DOCUMENT = 2
        const val MAX_CONTEXT_CHUNKS = 5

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

        /** FTS4 query-language operators that must never reach the MATCH argument. */
        val FTS_OPERATORS = setOf("and", "or", "not", "near")
    }

    /** Returns true if a word is a stop word, too short, or purely numeric. */
    private fun isStopWord(word: String): Boolean {
        val w = word.lowercase()
        return w in STOP_WORDS || w.length <= 2 || Regex("\\d").containsMatchIn(w)
    }

    /**
     * Conditional query expansion for weak/pronoun follow-ups.
     * Appends previous question if current query has <= 1 distinct content word.
     */
    private fun prepareSearchQuery(currentQuery: String, previousQuery: String?): String {
        val contentWords = currentQuery.split("\\s+".toRegex())
            .filter { it.length > 2 && !isStopWord(it) }

        return if (contentWords.size <= 1 && !previousQuery.isNullOrEmpty()) {
            "$previousQuery$currentQuery"
        } else {
            currentQuery
        }
    }

    /**
     * Diversified Reciprocal Rank Fusion (RRF) with per-document limits.
     * Merges keyword and semantic results, enforcing MAX_CHUNKS_PER_DOCUMENT per doc.
     */
    private fun fuseAndDeduplicate(
        ftsResults: List<DocumentChunk>,
        vectorResults: List<DocumentChunk>,
        limit: Int
    ): List<DocumentChunk> {
        val scores = mutableMapOf<String, Float>()
        val chunkMap = mutableMapOf<String, DocumentChunk>()
        val docCountMap = mutableMapOf<String, Int>()

        // RRF scoring (k = 60)
        ftsResults.forEachIndexed { rank, chunk ->
            chunkMap[chunk.id] = chunk
            scores[chunk.id] = (scores[chunk.id] ?: 0f) + 1f / (60f + rank + 1)
        }
        vectorResults.forEachIndexed { rank, chunk ->
            chunkMap[chunk.id] = chunk
            scores[chunk.id] = (scores[chunk.id] ?: 0f) + 1f / (60f + rank + 1)
        }

        // Enforce maximum MAX_CHUNKS_PER_DOCUMENT per doc
        return scores.entries
            .sortedByDescending { it.value }
            .mapNotNull { entry -> chunkMap[entry.key] }
            .filter { chunk ->
                val currentCount = docCountMap.getOrDefault(chunk.documentName, 0)
                if (currentCount < MAX_CHUNKS_PER_DOCUMENT) {
                    docCountMap[chunk.documentName] = currentCount + 1
                    true
                } else {
                    false
                }
            }
            .take(limit)
    }

    /** Splits a natural-language question into distinctive retrieval terms. */
    private fun extractTerms(query: String): List<String> =
        query.lowercase()
            .split(Regex("[^a-z0-9]+"))
            .filter { it.length >= MIN_TERM_LENGTH }
            .filter { it !in STOP_WORDS }
            .filter { it !in FTS_OPERATORS }
            .distinct()
            .take(MAX_QUERY_TERMS)

    /** Builds an FTS4 MATCH expression as an OR of unquoted prefix terms. */
    private fun buildMatchExpression(terms: List<String>): String {
        if (terms.isEmpty()) return ""
        return terms.joinToString(" OR ") { "$it*" }
    }

    /** Light suffix stripping for term matching. */
    private fun stem(token: String): String = token.lowercase()
        .removeSuffix("ing")
        .removeSuffix("ed")
        .removeSuffix("es")
        .removeSuffix("s")

    /** Suffix-tolerant term match. */
    private fun matchesTerm(word: String, term: String): Boolean {
        val w = stem(word)
        val t = stem(term)
        if (w.isEmpty() || t.isEmpty()) return false
        if (w.startsWith(t) || t.startsWith(w)) return true
        if (w.length < 5 || t.length < 5) return false
        var common = 0
        while (common < minOf(w.length, t.length) && w[common] == t[common]) common++
        return common >= 5
    }

    /** Number of DISTINCT query terms this chunk covers. */
    private fun countMatches(content: String, terms: List<String>): Int {
        val words = content.lowercase()
            .split(Regex("[^a-z0-9]+"))
            .filter { it.isNotEmpty() }
        var distinct = 0
        for (term in terms) {
            if (words.any { matchesTerm(it, term) }) distinct++
        }
        return distinct
    }

    /** Scores a chunk by IDF-weighted distinct term matches. */
    private fun scoreChunk(content: String, terms: List<String>, idfWeights: Map<String, Float>): Float {
        val words = content.lowercase()
            .split(Regex("[^a-z0-9]+"))
            .filter { it.isNotEmpty() }
        var weightedDistinct = 0f
        var occurrences = 0
        for (term in terms) {
            var matched = false
            for (word in words) {
                if (matchesTerm(word, term)) {
                    occurrences++
                    if (!matched) {
                        weightedDistinct += idfWeights[term] ?: 1f
                        matched = true
                    }
                }
            }
        }
        return weightedDistinct * 100 + minOf(occurrences, 99)
    }

    override suspend fun searchKeywords(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val terms = extractTerms(query)
            if (terms.isEmpty()) {
                return@withContext emptyList<DocumentChunk>()
            }
            val matchExpression = buildMatchExpression(terms)
            val sql = "SELECT c.* FROM chunks c " +
                "JOIN fts_chunks f ON c.rowid = f.rowid " +
                "WHERE fts_chunks MATCH ? " +
                "LIMIT ?"
            val candidates = chunkDao.searchByKeyword(
                SimpleSQLiteQuery(sql, arrayOf(matchExpression, CANDIDATE_LIMIT))
            )
            val totalCandidates = candidates.size.coerceAtLeast(1)
            val docFreq = mutableMapOf<String, Int>()
            for (term in terms) {
                var df = 0
                for (candidate in candidates) {
                    val words = candidate.content.lowercase()
                        .split(Regex("[^a-z0-9]+"))
                        .filter { it.isNotEmpty() }
                    if (words.any { matchesTerm(it, term) }) df++
                }
                docFreq[term] = df
            }
            val idfWeights = terms.associateWith { term ->
                val df = docFreq[term] ?: 1
                (Math.log(totalCandidates.toDouble() / (df + 1.0)) + 1.0).toFloat()
            }

            val results = candidates
                .map { it to scoreChunk(it.content, terms, idfWeights) }
                .filter { it.second >= MIN_SCORE }
                .sortedWith(
                    compareByDescending<Pair<ChunkEntity, Float>> { it.second }
                        .thenBy { it.first.content.length }
                )
                .groupBy { it.first.documentName }
                .values
                .flatMap { it.take(MAX_CHUNKS_PER_DOCUMENT) }
                .sortedByDescending { it.second }
                .take(limit)
                .map { it.first.toDocumentChunk() }
            val distinctDocCount = results.map { it.documentName }.distinct().size
            val topDocName = results.firstOrNull()?.documentName ?: "none"
            Log.d(
                TAG,
                "keyword: terms=[${terms.joinToString(",")}] candidates=${candidates.size} docs=$distinctDocCount top=$topDocName"
            )
            results
        }
    }

    override suspend fun searchSemantic(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmed = query.trim()
            if (trimmed.isEmpty()) return@withContext emptyList()
            val queryVector = embedder.embed(trimmed)
            if (queryVector == null) {
                Log.i(TAG, "searchSemantic: model/vocab unavailable - skipping vector side")
                return@withContext emptyList()
            }

            val rows = embeddingDao.getAll()
            val scored = ArrayList<Pair<String, Float>>(rows.size)
            for (row in rows) {
                val vector = VectorSearchUtils.toFloatArray(row.embedding)
                if (vector.size != queryVector.size) continue
                scored.add(row.chunkId to VectorSearchUtils.cosineSimilarity(queryVector, vector))
            }

            val topIds = scored.sortedByDescending { it.second }.take(limit).map { it.first }
            Log.i(TAG, "searchSemantic: ranked ${rows.size} vectors for '${trimmed.take(40)}'")
            val results = topIds.mapNotNull { id -> chunkDao.getChunkById(id)?.toDocumentChunk() }
            if (results.isNotEmpty()) {
                Log.d(TAG, "searchSemantic: top hit '${results[0].documentName}' p${results[0].pageNumber} score=${scored.maxOf { it.second }}")
            }
            results
        }
    }

    override suspend fun searchHybrid(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmedQuery = query.trim()
            if (trimmedQuery.isBlank()) return@withContext emptyList()

            // 1. Run keyword and vector searches independently
            val keywordResults = searchKeywords(trimmedQuery, limit * 3)
            val vectorResults = searchSemantic(trimmedQuery, limit * 3)

            // 2. Reciprocal Rank Fusion (RRF)
            val scores = mutableMapOf<DocumentChunk, Float>()
            val k = 60f

            keywordResults.forEachIndexed { index, chunk ->
                scores[chunk] = scores.getOrDefault(chunk, 0f) + (1f / (k + index + 1))
            }

            vectorResults.forEachIndexed { index, chunk ->
                scores[chunk] = scores.getOrDefault(chunk, 0f) + (1f / (k + index + 1))
            }

            // 3. Return top-ranked chunks in global RRF order with max 2 chunks per doc
            val docCounts = mutableMapOf<String, Int>()
            scores.entries
                .sortedByDescending { it.value }
                .map { it.key }
                .filter { chunk ->
                    val count = docCounts.getOrDefault(chunk.documentName, 0)
                    if (count < MAX_CHUNKS_PER_DOCUMENT) {
                        docCounts[chunk.documentName] = count + 1
                        true
                    } else {
                        false
                    }
                }
                .take(limit)
        }
    }

    private fun ChunkEntity.toDocumentChunk() = DocumentChunk(
        id = id,
        documentName = documentName,
        pageNumber = pageNumber,
        content = content,
        tokenCount = tokenCount
    )
}

