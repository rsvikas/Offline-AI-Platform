package com.offlineai.platform.core.document.engine.llm

import com.offlineai.platform.core.document.engine.models.DocumentChunk

/**
 * Builds context-aware prompts with proper citation formatting.
 *
 * The assistant role is **never** hard-coded here. It comes from the pack's
 * `manifest.json` (`role_persona`) and is passed in by the caller - the app
 * reads it with `PackManifest.load(context).rolePersona`. When the pack ships no
 * persona (or a blank one), [DEFAULT_ROLE_PERSONA] is used instead. No domain
 * vocabulary is compiled into this file, and there is no "if the text mentions X
 * then Y" rule.
 */
object PromptBuilder {

    /**
     * Generic persona used only when the pack provides none.
     *
     * Domain-neutral by construction: the pack decides the role, this file never
     * does. Kept identical to the backend's `AUTO_PERSONA_FALLBACK` so a pack
     * built by the Creator Portal and the fallback here say the same thing.
     */
    const val DEFAULT_ROLE_PERSONA =
        "You are a precise assistant answering only from the documents given."

    /** Citation and grounding rules. Structural only - nothing domain-specific. */
    private val ANSWERING_RULES = """
        1. Answer questions based strictly on the provided document context
        2. Every factual claim must be cited with [Document Name, Page X]
        3. If the context doesn't contain sufficient information, clearly state this
        4. Use the exact names, titles and reference numbers as written in the context
        5. Format all citations exactly as [Document Name, Page X]

        Always add citation tags to any factual information you provide, even if it's just one sentence.
        If your answer relies entirely on one document, cite that document.
        If your answer combines multiple documents, cite all relevant ones.

        Context format:
        [Document Name, Page X] - Content snippet

        Context provided will contain document snippets that you can reference.
    """.trimIndent()

    /**
     * Return the pack's persona, or the generic fallback when it ships none.
     */
    fun personaOrDefault(rolePersona: String?): String =
        rolePersona?.trim().takeUnless { it.isNullOrEmpty() } ?: DEFAULT_ROLE_PERSONA

    /**
     * Build a complete prompt with context for LLM generation
     *
     * @param query The user question
     * @param chunks Retrieved document chunks (top 3-5)
     * @param rolePersona The pack's `role_persona`; null/blank uses
     *   [DEFAULT_ROLE_PERSONA]
     * @return Formatted prompt ready for LLM
     */
    fun buildRagPrompt(
        query: String,
        chunks: List<DocumentChunk>,
        rolePersona: String? = null
    ): String {
        val contextSections = chunks.joinToString("\n\n") { chunk ->
            "[${chunk.documentName}, Page ${chunk.pageNumber}] - ${chunk.content}"
        }

        return """
            ${personaOrDefault(rolePersona)} You must:
            $ANSWERING_RULES

            The user is asking: "$query"

            Context provided:
            $contextSections

            Please answer the question based ONLY on the provided context.
            If the context doesn't contain enough information, explicitly state this.
            Always cite sources using the exact format [Document Name, Page X].
        """.trimIndent()
    }

    /**
     * Build a fallback prompt when no context is available
     *
     * @param query The user question
     * @param rolePersona The pack's `role_persona`; null/blank uses
     *   [DEFAULT_ROLE_PERSONA]
     */
    fun buildFallbackPrompt(query: String, rolePersona: String? = null): String {
        return """
            ${personaOrDefault(rolePersona)} You must:
            $ANSWERING_RULES

            The user is asking: "$query"

            Context: None available
            No document chunks were retrieved to answer this question.

            Please explain that this question cannot be answered with the available documents.
        """.trimIndent()
    }
}
