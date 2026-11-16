package com.offlineai.platform.core.database

import androidx.sqlite.db.SimpleSQLiteQuery

object Fts5QueryBuilder {
    
    /**
     * Builds an FTS5 query for the given search terms.
     *
     * @param query The user's search query
     * @param limit The maximum number of results (clamped 1..50)
     * @return A SimpleSQLiteQuery or null if no valid query can be constructed
     */
    fun buildQuery(query: String, limit: Int = 5): SimpleSQLiteQuery? {
        if (query.isBlank()) return null
        
        // Sanitize and build query terms - escape quotes and handle special characters
        val sanitizedTerms = query.split(Regex("\\s+"))
            .map { it.trim() }
            .filter { it.isNotEmpty() }
            .map { sanitizeTerm(it) }
            .filter { it.isNotEmpty() }
        
        if (sanitizedTerms.isEmpty()) return null
        
        // Build the FTS5 MATCH clause with AND logic
        val matchClause = sanitizedTerms.joinToString(" AND ") { "\"$it\"" }
        
        // Use bm25 ranking with document name boost 
        val sql = """
            SELECT c.id, c.documentName, c.pageNumber, c.content, c.tokenCount,
                   snippet(fts_chunks, 2, char(2), char(3), '…', 24) AS snippet,
                   bm25(fts_chunks, 5.0, 0.0, 1.0) AS score
            FROM fts_chunks JOIN chunks c ON c.rowId = fts_chunks.rowid
            WHERE fts_chunks MATCH ?
            ORDER BY score, c.rowId
            LIMIT ?
        """.trimIndent()
        
        val limitClamped = limit.coerceIn(1, 50)
        return SimpleSQLiteQuery(sql, arrayOf(matchClause, limitClamped.toString()))
    }
    
    /**
     * Sanitizes a term for FTS5 by removing or neutralizing special characters.
     */
    private fun sanitizeTerm(term: String): String {
        // If term already contains quotes, escape inner quotes
        if (term.contains('"')) {
            return term.replace("\"", "\"\"")
        }
        // Remove characters that are special to FTS5 syntax and stay as literals
        // But allow common legal characters like -,:,* for section numbers and extensions
        val sanitized = term.replace(Regex("[*\\-\\(\\)]"), " ").trim()
        return sanitized.takeIf { it.isNotEmpty() } ?: ""
    }
}