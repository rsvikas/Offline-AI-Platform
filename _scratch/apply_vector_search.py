from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
DB_SRC = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database"

TOKENIZER = DB_SRC / "embedding/WordPieceTokenizer.kt"
EMBEDDER = DB_SRC / "embedding/OnDeviceEmbedder.kt"
VECTOR_UTILS = DB_SRC / "VectorSearchUtils.kt"
EMBEDDING_DAO = DB_SRC / "dao/EmbeddingDao.kt"
REPO = DB_SRC / "DocumentRepository.kt"
HYBRID = DB_SRC / "HybridSearchEngine.kt"
APP_GRADLE = ROOT / "app/build.gradle.kts"
DB_GRADLE = ROOT / "core/database/build.gradle.kts"

FILES = {}

FILES[TOKENIZER] = '''package com.offlineai.platform.core.database.embedding

/**
 * Minimal BERT WordPiece tokenizer for all-MiniLM-L6-v2, faithful to the
 * HuggingFace BertTokenizer pipeline:
 *
 *  1. Basic tokenization: whitespace clean-up, lowercasing, accent stripping
 *     (NFD + remove combining marks) and punctuation splitting.
 *  2. WordPiece: greedy longest-match-first subword segmentation, where
 *     continuation pieces carry the "##" prefix and any unmatchable word
 *     becomes [UNK].
 *  3. Wraps the sequence in [CLS] ... [SEP] and truncates to [maxTokens]
 *     tokens (the same limit the Python builder used for stored embeddings).
 *
 * Pure Kotlin with no Android dependencies, so it stays trivially testable.
 */
class WordPieceTokenizer(
    private val vocab: Map<String, Int>,
    private val maxTokens: Int,
    private val lowercase: Boolean = true,
) {
    class Encoding(val inputIds: IntArray, val attentionMask: IntArray)

    private val unkId = vocab["[UNK]"] ?: error("Vocabulary is missing [UNK]")
    private val clsId = vocab["[CLS]"] ?: error("Vocabulary is missing [CLS]")
    private val sepId = vocab["[SEP]"] ?: error("Vocabulary is missing [SEP]")
    private val maxWordChars = 100 // HuggingFace max_chars_per_word

    fun encode(text: String): Encoding {
        val ids = mutableListOf(clsId)
        for (word in basicTokenize(text)) {
            for (piece in wordPiece(word)) {
                if (ids.size == maxTokens - 1) break // reserve room for [SEP]
                ids += vocab[piece] ?: unkId
            }
            if (ids.size == maxTokens - 1) break
        }
        ids += sepId
        return Encoding(ids.toIntArray(), IntArray(ids.size) { 1 })
    }

    /** Greedy longest-match-first WordPiece segmentation of one "word". */
    private fun wordPiece(word: String): List<String> {
        if (word.length > maxWordChars) return listOf("[UNK]")
        val pieces = mutableListOf<String>()
        var start = 0
        while (start < word.length) {
            var end = word.length
            var match: String? = null
            while (start < end) {
                var candidate = word.substring(start, end)
                if (start > 0) candidate = "##$candidate"
                if (vocab.containsKey(candidate)) {
                    match = candidate
                    break
                }
                end--
            }
            if (match == null) return listOf("[UNK]") // whole word -> [UNK]
            pieces += match
            start = end
        }
        return pieces
    }

    /** BasicTokenizer stage: clean, lowercase, strip accents, split punctuation. */
    private fun basicTokenize(text: String): List<String> {
        var cleaned = text.replace(Regex("\\s+"), " ").trim()
        if (lowercase) cleaned = cleaned.lowercase()
        cleaned = java.text.Normalizer.normalize(cleaned, java.text.Normalizer.Form.NFD)
            .replace(Regex("\\p{Mn}"), "")
        val tokens = mutableListOf<String>()
        val current = StringBuilder()
        for (ch in cleaned) {
            if (ch.isLetterOrDigit()) {
                current.append(ch)
            } else {
                if (current.isNotEmpty()) {
                    tokens += current.toString()
                    current.clear()
                }
                if (!ch.isWhitespace()) tokens += ch.toString() // punctuation split
            }
        }
        if (current.isNotEmpty()) tokens += current.toString()
        return tokens
    }
}
'''

FILES[EMBEDDER] = '''package com.offlineai.platform.core.database.embedding

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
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
 * Required asset files (drop into app/src/main/assets/models/):
 *   - all-MiniLM-L6-v2.onnx       ONNX export of the sentence transformer
 *   - all-MiniLM-L6-v2-vocab.txt  BERT WordPiece vocabulary, one token per line
 *
 * Until those files are bundled, [embed] returns null and vector search
 * degrades gracefully to keyword-only results (the app never crashes).
 */
class OnDeviceEmbedder @Inject constructor(
    @ApplicationContext private val context: Context,
) {
    companion object {
        private const val TAG = "OnDeviceEmbedder"
        private const val MODEL_ASSET = "models/all-MiniLM-L6-v2.onnx"
        private const val VOCAB_ASSET = "models/all-MiniLM-L6-v2-vocab.txt"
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
        val ortSession = ensureLoaded() ?: return null
        val wordPieceTokenizer = tokenizer ?: return null
        return try {
            val encoding = wordPieceTokenizer.encode(text)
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
            null
        }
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
            val value = result[outputName]?.value ?: return null
            return when {
                // token-level output [batch][seq][hidden] -> masked mean pooling + normalize
                value is Array<*> && value.firstOrNull() is Array<*> -> {
                    @Suppress("UNCHECKED_CAST")
                    val tokenVectors = value as Array<Array<FloatArray>>
                    meanPool(tokenVectors[0], attentionMask)
                }
                // sentence-level output [batch][hidden] -> normalize only
                value is Array<*> && value.firstOrNull() is FloatArray -> {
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
'''

FILES[VECTOR_UTILS] = '''package com.offlineai.platform.core.database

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
'''

FILES[EMBEDDING_DAO] = '''package com.offlineai.platform.core.database.dao

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import com.offlineai.platform.core.database.entities.EmbeddingEntity

@Dao
interface EmbeddingDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    suspend fun insertAll(embeddings: List<EmbeddingEntity>)

    @Query("SELECT * FROM embeddings WHERE chunk_id IN (:chunkIds)")
    suspend fun getByChunkIds(chunkIds: List<String>): List<EmbeddingEntity>

    /**
     * Bulk read for semantic search: every chunk vector is ranked in memory
     * (cosine similarity in Kotlin). 27 documents / ~4.3k chunks fit
     * comfortably; revisit with SQL-side ranking if the corpus grows a lot.
     */
    @Query("SELECT * FROM embeddings")
    suspend fun getAll(): List<EmbeddingEntity>

    @Query("SELECT COUNT(*) FROM embeddings")
    suspend fun getCount(): Int
}
'''

FILES[REPO] = '''package com.offlineai.platform.core.database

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

    /** FTS4 keyword search (unchanged). Prefix '*' makes "contr" match "contract". */
    override suspend fun searchKeywords(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmed = query.trim()
            if (trimmed.isEmpty()) {
                return@withContext emptyList<DocumentChunk>()
            }
            val ftsQuery = if (trimmed.endsWith("*")) trimmed else "$trimmed*"
            val sql = "SELECT * FROM chunks " +
                "WHERE rowid IN (SELECT rowid FROM fts_chunks WHERE fts_chunks MATCH ? LIMIT ?)"
            val chunkEntities = chunkDao.searchByKeyword(
                SimpleSQLiteQuery(sql, arrayOf(ftsQuery, limit))
            )
            chunkEntities.map { it.toDocumentChunk() }
        }
    }

    /**
     * Semantic vector search, computed entirely on-device:
     *  1. embed the query with the local ONNX model (null -> unavailable),
     *  2. load every stored chunk vector from the embeddings table,
     *  3. cosine similarity in Kotlin via VectorSearchUtils,
     *  4. return the top [limit] chunks as DocumentChunk.
     */
    override suspend fun searchSemantic(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            val trimmed = query.trim()
            if (trimmed.isEmpty()) return@withContext emptyList()
            val queryVector = embedder.embed(trimmed)
                ?: return@withContext emptyList() // model/vocab not bundled yet

            val rows = embeddingDao.getAll()
            val scored = ArrayList<Pair<String, Float>>(rows.size)
            for (row in rows) {
                val vector = VectorSearchUtils.toFloatArray(row.embedding)
                if (vector.size != queryVector.size) continue // dimension mismatch guard
                scored.add(row.chunkId to VectorSearchUtils.cosineSimilarity(queryVector, vector))
            }

            val topIds = scored.sortedByDescending { it.second }.take(limit).map { it.first }
            topIds.mapNotNull { id -> chunkDao.getChunkById(id)?.toDocumentChunk() }
        }
    }

    /**
     * Hybrid search: runs FTS4 keyword search and on-device semantic search in
     * parallel and merges both ranked lists with Reciprocal Rank Fusion (RRF).
     * While the embedding model is not bundled yet, the semantic side returns
     * an empty list and the fusion degrades to pure keyword ranking.
     */
    override suspend fun searchHybrid(query: String, limit: Int): List<DocumentChunk> {
        return withContext(ioDispatcher) {
            HybridSearchEngine(this@DocumentRepositoryImpl).searchHybrid(query, limit)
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
'''

# HybridSearchEngine: make the semantic side true RRF (was a linear decay)
hybrid = HYBRID.read_text(encoding="utf-8")
old_scorer = '''    private fun calculateSemanticScore(rank: Int): Float {
        // Assuming higher rank means better similarity, so inverse the rank for scoring
        // In a real system we would compute actual cosine similarity
        return max(0f, 1.0f - (rank - 1) * 0.02f) // Simplified scoring
    }'''
new_scorer = '''    private fun calculateSemanticScore(rank: Int): Float {
        // True Reciprocal Rank Fusion: both lists contribute 1 / (k + rank)
        return 1.0f / (RRF_K + rank)
    }'''
assert old_scorer in hybrid, "calculateSemanticScore block not found"
hybrid = hybrid.replace(old_scorer, new_scorer)
HYBRID.write_bytes(hybrid.encode("utf-8"))
print("patched HybridSearchEngine.kt (true RRF on both lists)")

# Gradle: ONNX Runtime dependency (app per task; core/database needs it to compile)
app_gradle = APP_GRADLE.read_text(encoding="utf-8")
app_anchor = '''    // WorkManager for telemetry
    implementation(libs.work.runtime.ktx)
'''
assert app_anchor in app_gradle, "app gradle anchor not found"
app_gradle = app_gradle.replace(app_anchor, app_anchor + '''
    // ONNX Runtime for on-device embeddings (all-MiniLM-L6-v2)
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.31.1")
''')
APP_GRADLE.write_bytes(app_gradle.encode("utf-8"))
print("patched app/build.gradle.kts (onnxruntime-android)")

db_gradle = DB_GRADLE.read_text(encoding="utf-8")
db_anchor = '''    // Room dependencies
    implementation(libs.room.runtime)
    implementation(libs.room.ktx)
    ksp(libs.room.compiler)
'''
assert db_anchor in db_gradle, "db gradle anchor not found"
db_gradle = db_gradle.replace(db_anchor, db_anchor + '''
    // ONNX Runtime — OnDeviceEmbedder compiles in this module, so the runtime
    // must be on this module's classpath (same artifact the app also declares).
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.31.1")
''')
DB_GRADLE.write_bytes(db_gradle.encode("utf-8"))
print("patched core/database/build.gradle.kts (onnxruntime-android)")

for path, content in FILES.items():
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    print("wrote", path.name)

repo_text = REPO.read_text(encoding="utf-8")
assert "embeddingDao: EmbeddingDao" in repo_text
assert "embedder.embed(trimmed)" in repo_text
assert "HybridSearchEngine(this@DocumentRepositoryImpl)" in repo_text
assert "VectorSearchUtils.toFloatArray" in repo_text
assert "cosineSimilarity(queryVector, vector)" in repo_text
assert VECTOR_UTILS.read_text(encoding="utf-8").count("toFloatArray") == 1
assert EMBEDDING_DAO.read_text(encoding="utf-8").count("getAll()") == 1
assert EMBEDDER.read_text(encoding="utf-8").count("ai.onnxruntime") == 3
assert TOKENIZER.exists()
assert "onnxruntime-android:1.31.1" in APP_GRADLE.read_text(encoding="utf-8")
assert "onnxruntime-android:1.31.1" in DB_GRADLE.read_text(encoding="utf-8")
assert HYBRID.read_text(encoding="utf-8").count("1.0f / (RRF_K + rank)") == 2
print("ALL EDITS OK")