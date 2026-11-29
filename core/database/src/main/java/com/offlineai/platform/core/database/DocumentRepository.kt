package com.offlineai.platform.core.database

import android.os.SystemClock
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
private const val DIAG = "DiagLog"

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
        /**
         * Distinct query terms entering the FTS MATCH expression. Kept generous so
         * that synonym expansions appended after the original question still reach
         * the keyword branch instead of being truncated away.
         */
        const val MAX_QUERY_TERMS = 16
        const val CANDIDATE_LIMIT = 600
        /** Per-branch candidate window entering hybrid RRF fusion (keyword + vector). */
        const val HYBRID_CANDIDATE_LIMIT = 100
        const val MIN_SCORE = 1f
        const val MAX_CHUNKS_PER_DOCUMENT = 2
        /** Per-document cap for the document owning the top-ranked passage. */
        const val MAX_CHUNKS_TOP_DOCUMENT = 3

        const val MAX_CONTEXT_CHUNKS = 5
        const val MAX_CHUNKS_PER_PAGE = 1

        /** Snippet cap for the gen[retrieval] ranking diagnostics. */
        const val RETRIEVAL_SNIPPET_CHARS = 140

        /** Numeric reference tokens kept from one query ("section 42", "rule 5(2)"). */
        const val MAX_NUMBER_TOKENS = 4

        /**
         * Additive boost for a matched query number in keyword scores (whose scale
         * is ~100 per matched term), so the passage that carries "42" outranks an
         * index page that merely lists it.
         */
        const val NUMBER_MATCH_BOOST = 200f

        /** Weight of a number match that comes without any content-term match. */
        const val NUMBER_ONLY_WEIGHT = 0.5f

        /** Multiplicative factor per number match for fused RRF scores (~1/60). */
        const val RRF_NUMBER_MATCH_BOOST = 2f

        /**
         * RRF fusion weights: the semantic (vector) side counts double the keyword
         * (FTS) side, so an equally-ranked vector hit outranks a keyword hit. A
         * chunk missing from one list contributes zero from that list, as before.
         */
        const val FTS_WEIGHT = 1.0f
        const val VECTOR_WEIGHT = 2.0f

        /** At most this many numbers of one query can boost a single chunk. */
        const val MAX_NUMBER_MATCHES = 2

        /** Score multiplier for index / contents chunks when body hits are available. */
        const val INDEX_PENALTY = 0.5f

        /**
         * Phrases that mark index / table-of-contents pages. Domain-agnostic: they
         * only describe document navigation, never a subject, authority or title.
         */
        val INDEX_MARKERS = listOf(
            "arrangement of sections",
            "arrangement of rules",
            "arrangement of articles",
            "table of contents",
            "contents"
        )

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

        // RRF scoring (k = 60)
        ftsResults.forEachIndexed { rank, chunk ->
            chunkMap[chunk.id] = chunk
            scores[chunk.id] = (scores[chunk.id] ?: 0f) + 1f / (60f + rank + 1)
        }
        vectorResults.forEachIndexed { rank, chunk ->
            chunkMap[chunk.id] = chunk
            scores[chunk.id] = (scores[chunk.id] ?: 0f) + 1f / (60f + rank + 1)
        }

        // Keep score order, then apply per-page / per-document diversity
        val ordered = scores.entries
            .sortedByDescending { it.value }
            .mapNotNull { entry -> chunkMap[entry.key] }
        return selectDiverse(ordered, limit)
    }

    /**
     * Walks [ranked] in score order and keeps at most [MAX_CHUNKS_PER_PAGE] chunk
     * per (documentName, pageNumber). The document owning the top-ranked passage
     * may contribute up to [MAX_CHUNKS_TOP_DOCUMENT] chunks; every other document
     * is capped at [MAX_CHUNKS_PER_DOCUMENT]. This keeps the most relevant document
     * in the context while stopping one long page or one repetitive document from
     * filling the whole context window. The relative order of the kept chunks is
     * unchanged.
     */
    private fun selectDiverse(ranked: List<DocumentChunk>, limit: Int): List<DocumentChunk> {
        if (limit <= 0) return emptyList()
        val pageCounts = mutableMapOf<Pair<String, Int>, Int>()
        val docCounts = mutableMapOf<String, Int>()
        // The document owning the top-ranked passage gets the larger cap, so the
        // single most relevant document can contribute enough context to answer.
        val topDocument = ranked.firstOrNull()?.documentName
        val selected = ArrayList<DocumentChunk>(minOf(limit, ranked.size))
        for (chunk in ranked) {
            if (selected.size >= limit) break
            val pageKey = chunk.documentName to chunk.pageNumber
            if (pageCounts.getOrDefault(pageKey, 0) >= MAX_CHUNKS_PER_PAGE) continue
            val docCap = if (chunk.documentName == topDocument) {
                MAX_CHUNKS_TOP_DOCUMENT
            } else {
                MAX_CHUNKS_PER_DOCUMENT
            }
            if (docCounts.getOrDefault(chunk.documentName, 0) >= docCap) continue
            pageCounts[pageKey] = pageCounts.getOrDefault(pageKey, 0) + 1
            docCounts[chunk.documentName] = docCounts.getOrDefault(chunk.documentName, 0) + 1
            selected.add(chunk)
        }
        return selected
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

    /**
     * Builds an FTS4 MATCH expression as an OR of unquoted prefix terms, plus any
     * numeric reference tokens quoted exactly so "5" never drags in "50"/"500".
     */
    private fun buildMatchExpression(terms: List<String>, numbers: List<String> = emptyList()): String {
        val parts = terms.map { "$it*" } + numbers.distinct().map { "\"$it\"" }
        return parts.joinToString(" OR ")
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

    /**
     * Numeric reference tokens of [query] ("section 42", "rule 5(2)", "article 12").
     * Domain-agnostic: every run of digits counts, whatever label precedes it.
     */
    private fun extractNumericTokens(query: String): List<String> =
        Regex("\\d+").findAll(query.lowercase())
            .map { it.value }
            .distinct()
            .take(MAX_NUMBER_TOKENS)
            .toList()

    /** True when [content] looks like an index / table-of-contents page. */
    private fun isIndexLike(content: String): Boolean {
        val normalized = content.lowercase()
        return INDEX_MARKERS.any { normalized.contains(it) }
    }

    /** True when [content] carries [number] as its own token ("42", "42nd", "42(a)"). */
    private fun matchesNumber(content: String, number: String): Boolean =
        content.lowercase()
            .split(Regex("[^a-z0-9]+"))
            .any { token ->
                token == number ||
                    (token.startsWith(number) && !token[number.length].isDigit())
            }

    /**
     * Numeric-reference boost weight for [content], in multiples of
     * NUMBER_MATCH_BOOST. Full weight when the chunk carries a queried number AND
     * a content term, partial weight when it carries only the number (a body
     * passage may spell "42" out without ever writing the word "section"), and zero
     * when the query has no numbers - so non-numeric questions keep their current
     * ranking. Index / contents chunks never earn the boost: they list references
     * instead of discussing them.
     */
    private fun numberBoost(
        content: String,
        numbers: List<String>,
        terms: List<String>,
        contentMatches: Int
    ): Float {
        if (numbers.isEmpty() || isIndexLike(content)) return 0f
        val hits = numbers.count { matchesNumber(content, it) }
        if (hits == 0) return 0f
        val weight = if (terms.isEmpty() || contentMatches > 0) 1f else NUMBER_ONLY_WEIGHT
        return minOf(hits, MAX_NUMBER_MATCHES) * weight
    }

    /** True when [contents] hold a body chunk that carries one of the query [numbers]. */
    private fun hasBodyCandidate(contents: List<String>, numbers: List<String>): Boolean {
        if (numbers.isEmpty()) return false
        return contents.any { content ->
            !isIndexLike(content) && numbers.any { matchesNumber(content, it) }
        }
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

    override suspend fun searchKeywords(query: String, limit: Int): List<DocumentChunk> =
        searchKeywordsInternal(query, limit, diversify = true)

    /**
     * Shared keyword ranking used by both [searchKeywords] and [searchHybrid].
     * With [diversify] = true the list is thinned by [selectDiverse] (standalone
     * keyword search); with false the top-[limit] candidates are returned unchanged
     * so every ranked hit can contribute to hybrid RRF fusion.
     */
    private suspend fun searchKeywordsInternal(
        query: String,
        limit: Int,
        diversify: Boolean
    ): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val diagStart = SystemClock.elapsedRealtime()
            val terms = extractTerms(query)
            val numbers = extractNumericTokens(query)
            if (terms.isEmpty() && numbers.isEmpty()) {
                return@withContext emptyList<DocumentChunk>()
            }
            // Numeric tokens join the MATCH expression (quoted exactly) so a
            // "section 42" style question can still reach the body chunk that
            // spells the number out but not the word "section".
            val matchExpression = buildMatchExpression(terms, numbers)
            val sql = "SELECT c.* FROM chunks c " +
                "JOIN fts_chunks f ON c.rowid = f.rowid " +
                "WHERE fts_chunks MATCH ? " +
                "LIMIT ?"
            val diagBeforeFts = SystemClock.elapsedRealtime()
            val candidates = chunkDao.searchByKeyword(
                SimpleSQLiteQuery(sql, arrayOf(matchExpression, CANDIDATE_LIMIT))
            )
            val diagAfterFts = SystemClock.elapsedRealtime()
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

            // A body chunk carrying the queried number makes index / contents pages
            // redundant, so those are down-ranked instead of being removed.
            val bodyCandidateAvailable = hasBodyCandidate(candidates.map { it.content }, numbers)

            val results = candidates
                .map { candidate ->
                    val contentMatches = countMatches(candidate.content, terms)
                    var score = scoreChunk(candidate.content, terms, idfWeights)
                    if (bodyCandidateAvailable && isIndexLike(candidate.content)) {
                        score *= INDEX_PENALTY
                    }
                    score += numberBoost(candidate.content, numbers, terms, contentMatches) *
                        NUMBER_MATCH_BOOST
                    candidate to score
                }
                .filter { it.second >= MIN_SCORE }
                .sortedWith(
                    compareByDescending<Pair<ChunkEntity, Float>> { it.second }
                        .thenBy { it.first.content.length }
                )
                .map { it.first.toDocumentChunk() }
                .let { ranked -> if (diversify) selectDiverse(ranked, limit) else ranked.take(limit) }
            val diagDone = SystemClock.elapsedRealtime()
            if (numbers.isNotEmpty()) {
                Log.d(
                    TAG,
                    "keyword numbers=[${numbers.joinToString(",")}] bodyCandidate=$bodyCandidateAvailable"
                )
            }
            val distinctDocCount = results.map { it.documentName }.distinct().size
            val topDocName = results.firstOrNull()?.documentName ?: "none"
            Log.d(
                TAG,
                "keyword: terms=[${terms.joinToString(",")}] candidates=${candidates.size} docs=$distinctDocCount top=$topDocName"
            )
            logChunkDiagnostics("keyword", results)
            Log.d(
                DIAG,
                "keyword[stage] prep=${diagBeforeFts - diagStart}ms fts=${diagAfterFts - diagBeforeFts}ms rank=${diagDone - diagAfterFts}ms total=${diagDone - diagStart}ms"
            )
            Log.d(
                DIAG,
                "keyword[query] terms=[${terms.joinToString(",")}] numbers=[${numbers.joinToString(",")}] match='${matchExpression.take(160)}'"
            )
            Log.d(
                DIAG,
                "keyword[result] candidates=${candidates.size} selected=${results.size} docs=$distinctDocCount bodyCandidate=$bodyCandidateAvailable chars=${results.sumOf { it.content.length }}"
            )
            results
        }
    }

    override suspend fun searchSemantic(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmed = query.trim()
            if (trimmed.isEmpty()) return@withContext emptyList()
            val diagStart = SystemClock.elapsedRealtime()
            val queryVector = embedder.embed(trimmed)
            val diagAfterEmbed = SystemClock.elapsedRealtime()
            if (queryVector == null) {
                Log.i(TAG, "searchSemantic: model/vocab unavailable - skipping vector side")
                Log.d(DIAG, "semantic[stage] embed=${diagAfterEmbed - diagStart}ms skipped=model-unavailable total=${diagAfterEmbed - diagStart}ms")
                return@withContext emptyList()
            }

            val diagAfterLoad = SystemClock.elapsedRealtime()
            val rows = embeddingDao.getAll()
            val scored = ArrayList<Pair<String, Float>>(rows.size)
            for (row in rows) {
                val vector = VectorSearchUtils.toFloatArray(row.embedding)
                if (vector.size != queryVector.size) continue
                scored.add(row.chunkId to VectorSearchUtils.cosineSimilarity(queryVector, vector))
            }

            val diagAfterScore = SystemClock.elapsedRealtime()
            val topIds = scored.sortedByDescending { it.second }.take(limit).map { it.first }
            Log.i(TAG, "searchSemantic: ranked ${rows.size} vectors for '${trimmed.take(40)}'")
            val results = topIds.mapNotNull { id -> chunkDao.getChunkById(id)?.toDocumentChunk() }
            val diagDone = SystemClock.elapsedRealtime()
            if (results.isNotEmpty()) {
                Log.d(TAG, "searchSemantic: top hit '${results[0].documentName}' p${results[0].pageNumber} score=${scored.maxOf { it.second }}")
            }
            // Summary only - the per-vector scoring loop above never logs per vector.
            Log.d(
                DIAG,
                "semantic[stage] embed=${diagAfterEmbed - diagStart}ms load=${diagAfterLoad - diagAfterEmbed}ms score=${diagAfterScore - diagAfterLoad}ms hydrate=${diagDone - diagAfterScore}ms total=${diagDone - diagStart}ms"
            )
            Log.d(
                DIAG,
                "semantic[result] dims=${queryVector.size} vectors=${rows.size} scored=${scored.size} selected=${results.size} topScore=${scored.maxOfOrNull { it.second } ?: 0f} limit=$limit"
            )
            logChunkDiagnostics("semantic", results)
            results
        }
    }

    override suspend fun searchHybrid(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val diagStart = SystemClock.elapsedRealtime()
            val trimmedQuery = query.trim()
            if (trimmedQuery.isBlank()) return@withContext emptyList()

            // 1. Run keyword and vector searches independently. Each branch feeds a
            //    wide candidate window (HYBRID_CANDIDATE_LIMIT) into fusion so the two
            //    ranked lists can overlap instead of forming disjoint score tiers.
            val keywordResults = searchKeywordsInternal(
                trimmedQuery,
                HYBRID_CANDIDATE_LIMIT,
                diversify = false
            )
            val diagAfterKeyword = SystemClock.elapsedRealtime()
            val vectorResults = searchSemantic(trimmedQuery, HYBRID_CANDIDATE_LIMIT)

            val diagAfterVector = SystemClock.elapsedRealtime()
            // 2. Weighted Reciprocal Rank Fusion (RRF)
            val scores = mutableMapOf<DocumentChunk, Float>()
            val k = 60f

            keywordResults.forEachIndexed { index, chunk ->
                scores[chunk] = scores.getOrDefault(chunk, 0f) + FTS_WEIGHT / (k + index + 1)
            }

            vectorResults.forEachIndexed { index, chunk ->
                scores[chunk] = scores.getOrDefault(chunk, 0f) + VECTOR_WEIGHT / (k + index + 1)
            }

            // Fusion diagnostic: total unique fused candidates and how many appear in
            // both ranked lists. Overlap drives additive RRF and breaks score tiers.
            val keywordIds = keywordResults.mapTo(mutableSetOf()) { it.id }
            val overlap = vectorResults.count { it.id in keywordIds }
            Log.d(DIAG, "fused=${scores.size} overlap=$overlap")

            // 3. Re-rank the fused list for numeric references, then apply per-page
            //    and per-document diversity while keeping the score order intact.
            val terms = extractTerms(trimmedQuery)
            val numbers = extractNumericTokens(trimmedQuery)
            val bodyCandidateAvailable = hasBodyCandidate(scores.keys.map { it.content }, numbers)
            if (numbers.isNotEmpty()) {
                Log.d(
                    TAG,
                    "hybrid numbers=[${numbers.joinToString(",")}] bodyCandidate=$bodyCandidateAvailable"
                )
            }
            val ranked = scores.entries
                .map { entry ->
                    val chunk = entry.key
                    val boost = numberBoost(
                        chunk.content,
                        numbers,
                        terms,
                        countMatches(chunk.content, terms)
                    )
                    var score = entry.value
                    if (bodyCandidateAvailable && isIndexLike(chunk.content)) {
                        score *= INDEX_PENALTY
                    }
                    score *= 1f + boost * RRF_NUMBER_MATCH_BOOST
                    chunk to score
                }
                .sortedByDescending { it.second }
                .map { it.first }
            val diagAfterFuse = SystemClock.elapsedRealtime()
            // Diagnostic only: every fused candidate in rank order, before any top-K,
            // per-document or per-page truncation. Read-only - it does not touch
            // scores, ordering or the selection below.
            val ftsRanks = keywordResults.withIndex().associate { (index, chunk) -> chunk.id to index + 1 }
            val vectorRanks = vectorResults.withIndex().associate { (index, chunk) -> chunk.id to index + 1 }
            ranked.forEachIndexed { index, chunk ->
                val ftsRank = ftsRanks[chunk.id]?.toString() ?: "none"
                val vectorRank = vectorRanks[chunk.id]?.toString() ?: "none"
                Log.d(
                    DIAG,
                    "gen[retrieval] rank=${index + 1} doc=${chunk.documentName} page=${chunk.pageNumber} ftsRank=$ftsRank vectorRank=$vectorRank rrfScore=${scores[chunk] ?: 0f} snippet=${preview(chunk.content, RETRIEVAL_SNIPPET_CHARS)}"
                )
            }
            val selected = selectDiverse(ranked, limit)
            Log.d(DIAG, "gen[diversity] docCap=3(top)/2(others) pageCap=1")
            val diagDone = SystemClock.elapsedRealtime()
            Log.d(
                DIAG,
                "hybrid[stage] keyword=${diagAfterKeyword - diagStart}ms semantic=${diagAfterVector - diagAfterKeyword}ms fuse=${diagAfterFuse - diagAfterVector}ms select=${diagDone - diagAfterFuse}ms total=${diagDone - diagStart}ms"
            )
            Log.d(
                DIAG,
                "hybrid[result] query='${trimmedQuery.take(80)}' terms=[${terms.joinToString(",")}] numbers=[${numbers.joinToString(",")}] keywordHits=${keywordResults.size} vectorHits=${vectorResults.size} fused=${scores.size} selected=${selected.size} limit=$limit bodyCandidate=$bodyCandidateAvailable"
            )
            logChunkDiagnostics("hybrid", selected)
            selected
        }
    }

    /** One compact DiagLog line per chunk: document, page, char length, preview. */
    private fun logChunkDiagnostics(stage: String, chunks: List<DocumentChunk>) {
        chunks.forEachIndexed { index, chunk ->
            Log.d(
                DIAG,
                "$stage[$index] ${chunk.documentName} p${chunk.pageNumber} ${chunk.content.length}c :: ${preview(chunk.content)}"
            )
        }
    }

    /** Single-line, whitespace-collapsed preview of [content] for DiagLog output. */
    private fun preview(content: String, maxChars: Int = 160): String {
        val flat = content.replace(Regex("\\s+"), " ").trim()
        return if (flat.length <= maxChars) flat else flat.take(maxChars) + "..."
    }

    private fun ChunkEntity.toDocumentChunk() = DocumentChunk(
        id = id,
        documentName = documentName,
        pageNumber = pageNumber,
        content = content,
        tokenCount = tokenCount
    )
}

