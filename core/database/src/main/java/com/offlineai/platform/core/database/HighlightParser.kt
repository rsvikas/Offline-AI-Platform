package com.offlineai.platform.core.database

import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle

object HighlightParser {
    
    /**
     * Parses a snippet from FTS5 containing \u0002 and \u0003 markers and converts them to
     * bold styling for matching text.
     */
    fun parseSnippet(snippet: String?): AnnotatedString {
        if (snippet.isNullOrEmpty()) {
            return AnnotatedString("")
        }
        
        // FTS5 markers: \u0002 for start of match, \u0003 for end of match
        val annotatedString = buildAnnotatedString {
            var pos = 0
            var startMarker = snippet.indexOf('\u0002', pos)
            var endMarker = snippet.indexOf('\u0003', pos)
            
            while (startMarker != -1 && endMarker != -1 && pos < snippet.length) {
                // Append text before start marker
                if (startMarker > pos) {
                    append(snippet.substring(pos, startMarker))
                }
                
                // Mark the start of match
                val matchStart = startMarker + 1
                val matchEnd = endMarker
                
                if (matchEnd > matchStart) {
                    // Add bold styling to the matched text
                    withStyle(SpanStyle(fontWeight = androidx.compose.ui.text.font.FontWeight.Bold)) {
                        append(snippet.substring(matchStart, matchEnd))
                    }
                }
                
                // Move past the markers
                pos = endMarker + 1
                
                // Find next markers
                startMarker = snippet.indexOf('\u0002', pos)
                endMarker = snippet.indexOf('\u0003', pos)
            }
            
            // Append remaining text
            if (pos < snippet.length) {
                append(snippet.substring(pos))
            }
        }
        return annotatedString
    }
}