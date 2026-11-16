package com.offlineai.platform.core.llm

import org.junit.Test
import org.junit.Assert.*

class PromptBuilderTest {
    
    @Test
    fun testBuildPrompt() {
        val chunks = listOf(
            RagChunk(
                id = "1",
                documentName = "TestDoc.pdf",
                pageNumber = 5,
                content = "Sample content for testing purposes",
                score = 0.9f
            )
        )
        
        val query = "What is this document about?"
        val prompt = PromptBuilder.buildPrompt(chunks, query)
        
        assertTrue("Prompt should contain the document info", prompt.contains("[TestDoc.pdf, Page 5]"))
        assertTrue("Prompt should contain the query", prompt.contains(query))
        assertTrue("Prompt should contain context chunks", prompt.contains("Sample content"))
    }
    
    @Test
    fun testIsResponseAcceptable() {
        val emptyChunks = emptyList<RagChunk>()
        val chunks = listOf(
            RagChunk(
                id = "1",
                documentName = "TestDoc.pdf",
                pageNumber = 5,
                content = "Sample content",
                score = 0.9f
            )
        )
        
        assertFalse("Should not be acceptable with empty chunks", 
                   PromptBuilder.isResponseAcceptable("some response", emptyChunks))
        assertTrue("Should be acceptable with chunks", 
                  PromptBuilder.isResponseAcceptable("some response", chunks))
    }
}