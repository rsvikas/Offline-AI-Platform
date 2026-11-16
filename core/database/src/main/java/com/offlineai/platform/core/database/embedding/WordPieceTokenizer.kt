package com.offlineai.platform.core.database.embedding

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
