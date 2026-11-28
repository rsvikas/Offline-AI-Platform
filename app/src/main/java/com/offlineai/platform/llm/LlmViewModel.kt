package com.offlineai.platform.llm

import android.content.Context
import android.os.SystemClock
import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.database.dao.ChatHistoryDao
import com.offlineai.platform.core.database.entities.ChatHistoryEntity
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import com.offlineai.platform.core.modelmanager.ModelManager
import dagger.hilt.android.lifecycle.HiltViewModel
import dagger.hilt.android.qualifiers.ApplicationContext
import javax.inject.Inject
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** One source citation for a generated answer (exact document name + page). */
data class Citation(
    val documentName: String,
    val pageNumber: Int,
)

/** One finished question/answer exchange in the rolling in-memory transcript. */
data class ChatTurn(
    val question: String,
    val answer: String,
    val citations: List<Citation> = emptyList(),
    val contextChunks: List<DocumentChunk> = emptyList(),
)

/**
 * Drives the AI answer screen: model-download state and streaming LLM
 * generation with RAG context from the local knowledge base.
 *
 * UI states: Idle, Downloading, Generating, Completed - plus a non-fatal
 * Error state so the app never crashes while the model downloads or if
 * inference fails.
 */
@HiltViewModel
class LlmViewModel @Inject constructor(
    @ApplicationContext private val context: Context,
    private val modelManager: ModelManager,
    private val llmEngine: LlmEngine,
    private val documentRepository: DocumentRepository,
    private val chatHistoryDao: ChatHistoryDao,
) : ViewModel() {

    companion object {
        private const val TAG = "LlmViewModel"
        private const val DIAG = "DiagLog"

        /** Prompt dump chunk size: keeps every DiagLog line well under logcat's limit. */
        private const val PROMPT_DIAG_CHUNK = 1800

        /** Fallback reason vocabulary for DiagLog; see [fallbackReasonCode]. */
        private const val FALLBACK_REASON_NONE = "none"
        private const val FALLBACK_REASON_MODEL_REFUSAL = "model refusal"
        private const val FALLBACK_REASON_TIMEOUT = "timeout"
        private const val FALLBACK_REASON_CONTEXT_OVERFLOW = "context overflow"
        private const val FALLBACK_REASON_RUNNER_ERROR = "runner error"
        private const val FALLBACK_REASON_MEMORY_TRIM = "memory trim"
        private const val FALLBACK_REASON_EMPTY_OUTPUT = "empty output"
        private const val MAX_CONTEXT_CHUNKS = 5
        private const val MAX_CHUNK_CHARS = 600

        /**
         * Prompt context budget: only the top-ranked chunks reach the prompt, each
         * capped at [MAX_CHUNK_PROMPT_CHARS] characters. Retrieval itself is
         * untouched - every retrieved chunk still drives citations, SOURCES>>> and
         * the UI context list.
         */
        private const val MAX_PROMPT_CHUNKS = 3
        private const val MAX_CHUNK_PROMPT_CHARS = 700

        /** How far back from the cap a sentence terminator may sit to be used. */
        private const val SENTENCE_LOOKBACK_CHARS = 200

        /** Number of previous turns kept in the rolling in-memory transcript. */
        private const val MAX_HISTORY_TURNS = 2

        /** Answers stored in the transcript are truncated to this length. */
        private const val MAX_HISTORY_ANSWER_CHARS = 400

        /** Fallback answer; turns that produced it are not fed back as history. */
        private const val FALLBACK_ANSWER = "I cannot find the answer in the documents."

        /**
         * Response length caps, in words, injected into the prompt. Word counts
         * (not characters) keep generated answers comfortably inside the engine's
         * generation token budget: direct factual answers stay short, while
         * procedural or multi-step answers get enough room to finish every step.
         */
        private const val MAX_DIRECT_ANSWER_WORDS = 80
        private const val MAX_PROCEDURAL_ANSWER_WORDS = 180

        /**
         * [FALLBACK_ANSWER] reduced to lowercase words only, so a refusal is still
         * recognised when the model wraps it in quotes, markdown emphasis or stray
         * punctuation.
         */
        private val FALLBACK_ANSWER_NORMALIZED = normalizeForFallbackCheck(FALLBACK_ANSWER)

        /**
         * The refusal phrase without its leading pronoun and modal verb ("find the
         * answer in the documents"), so a paraphrased refusal such as "I could not
         * find the answer in the documents" is still recognised, while ordinary
         * grounded answers never contain that wording.
         */
        private val FALLBACK_CORE_NORMALIZED =
            FALLBACK_ANSWER_NORMALIZED.removePrefix("i ").substringAfter(" ")

        /** Lowercases [text] and reduces it to single-space separated words. */
        private fun normalizeForFallbackCheck(text: String): String =
            text.lowercase().replace(Regex("[^a-z0-9]+"), " ").trim()
    }

    sealed interface ResponseState {
        /** Model downloaded and ready; nothing generated yet. */
        data object Idle : ResponseState

        /** The .gguf model is still downloading (percent 0-100). */
        data class Downloading(val percent: Int) : ResponseState

        /** Streaming tokens; [text] is the partial answer generated so far.
         *  [contextChunks] holds what hybrid search fed to the model. */
        data class Generating(
            val question: String,
            val text: String,
            val contextChunks: List<DocumentChunk> = emptyList(),
        ) : ResponseState

        /** Generation finished with the full answer, its source citations, and
         *  the retrieved context chunks that grounded the answer. */
        data class Completed(
            val question: String,
            val answer: String,
            val citations: List<Citation>,
            val contextChunks: List<DocumentChunk> = emptyList(),
        ) : ResponseState

        /** Non-fatal error (download failed, model missing, inference error). */
        data class Error(val message: String) : ResponseState
    }

    private val _responseState = MutableStateFlow<ResponseState>(ResponseState.Idle)
    val responseState: StateFlow<ResponseState> = _responseState.asStateFlow()

    private val _draftQuestion = MutableStateFlow("")
    val draftQuestion: StateFlow<String> = _draftQuestion.asStateFlow()

    /**
     * Rolling in-memory transcript of the current session (no persistence).
     * Refusal turns (the grounding fallback answer) are never added, so a
     * follow-up question is answered fresh instead of echoing a refusal.
     * Exposed read-only so the answer screen can render the conversation.
     */
    private val _conversationHistory = MutableStateFlow<List<ChatTurn>>(emptyList())
    val conversationHistory: StateFlow<List<ChatTurn>> = _conversationHistory.asStateFlow()

    /**
     * Content-pack metadata read from `assets/manifest.json` (safe defaults when
     * the asset is missing or malformed). Exposed so the UI can render the pack's
     * [PackManifest.displayName] and, when present, its
     * [PackManifest.sampleQuestions]. Starts at [PackManifest.DEFAULT] and is
     * replaced once the asset has been read off the main thread.
     */
    private val _packManifest = MutableStateFlow(PackManifest.DEFAULT)
    val packManifest: StateFlow<PackManifest> = _packManifest.asStateFlow()

    init {
        // Load the content-pack manifest off the main thread. Safe defaults are
        // already published, so a missing or corrupt asset never blocks the UI.
        viewModelScope.launch(Dispatchers.IO) {
            _packManifest.value = PackManifest.load(context)
        }

        // Poll DownloadManager so the answer screen can show "Downloading model..."
        // while the .gguf is on its way.
        viewModelScope.launch(Dispatchers.IO) {
            while (isActive) {
                val current = _responseState.value
                // Never clobber a live generation or a finished answer.
                if (current is ResponseState.Idle || current is ResponseState.Downloading) {
                    when (val s = modelManager.queryDownloadState()) {
                        is ModelManager.DownloadState.Ready ->
                            if (current is ResponseState.Downloading) {
                                _responseState.value = ResponseState.Idle
                            }
                        is ModelManager.DownloadState.Downloading ->
                            _responseState.value = ResponseState.Downloading(s.percent)
                        is ModelManager.DownloadState.Failed ->
                            _responseState.value =
                                ResponseState.Error("Model download failed: ${s.reason}")
                        ModelManager.DownloadState.Idle -> {}
                    }
                }
                delay(1_000)
            }
        }
    }

    fun onQuestionChanged(newQuestion: String) {
        _draftQuestion.value = newQuestion
    }

    /**
     * Sends [question] to the local LLM with retrieved document context.
     * Streams tokens into [ResponseState.Generating] and finishes with
     * [ResponseState.Completed]. All failures land in a non-fatal Error state.
     *
     * Retrieval uses only the current question - never an expanded or merged
     * query - so a new question cannot inherit an earlier question's vocabulary
     * and documents. Reference resolution ("it", "the above") is the model's job,
     * and it gets what it needs from the recent-conversation block in the prompt.
     *
     * Refusal turns (the grounding fallback answer) are dropped from the rolling
     * transcript so follow-up questions do not echo refusals.
     */
    fun send(question: String) {
        val q = question.trim()
        if (q.isEmpty()) return
        val current = _responseState.value
        if (current is ResponseState.Generating || current is ResponseState.Downloading) return
        if (!llmEngine.isModelReady()) {
            // Requirement: the app must not crash if the model is still downloading.
            Log.w(TAG, "send() ignored - model not ready yet")
            _responseState.value =
                ResponseState.Error("The model is still downloading. Please wait and try again.")
            return
        }
        viewModelScope.launch(Dispatchers.IO) {
            // Diagnostics only: captured as soon as they are known so the catch
            // block can still report prompt/context sizes for a runner error.
            var diagPromptChars = -1
            var diagContextChars = -1
            var diagContextLength = 0
            var diagMaxTokens = 0
            var diagTruncated = false
            try {
                _responseState.value = ResponseState.Generating(q, "")

                val diagStart = SystemClock.elapsedRealtime()
                val diagStartWall = System.currentTimeMillis()

                // Retrieval uses ONLY the current question, never a query expanded
                // with earlier turns: doing that made a NEW question inherit the
                // previous topic's vocabulary and documents - asking about one
                // topic after a question on a different topic retrieved that
                // topic's documents instead of the correct ones. Reference
                // resolution ("it", "the above") is the model's job, and it gets
                // what it needs from the recent-conversation block in the prompt.
                val chunks = retrieveContext(q)
                val diagAfterRetrieval = SystemClock.elapsedRealtime()
                Log.d(
                    DIAG,
                    "retrieval wallMs=${diagAfterRetrieval - diagStart} chunks=${chunks.size} chars=${chunks.sumOf { it.content.length }} pages=[${chunks.joinToString(",") { "${it.documentName}#p${it.pageNumber}" }}]"
                )

                // GUARD: if no documents were retrieved, fail early without LLM
                // generation and refuse with the same grounded fallback answer.
                if (chunks.isEmpty()) {
                    _responseState.value =
                        ResponseState.Completed(q, FALLBACK_ANSWER, emptyList())
                    Log.d(
                        DIAG,
                        "generation skipped fallback=true reason=no-context wallStart=$diagStartWall totalMs=${SystemClock.elapsedRealtime() - diagStart}"
                    )
                    val noContextPreset = modelManager.selectPreset()
                    Log.d(
                        DIAG,
                        "gen[fallback] fallbackReason=$FALLBACK_REASON_EMPTY_OUTPUT detail=no-context-retrieved " +
                            "stopReason=${LlmEngine.STOP_NOT_RUN} " +
                            promptTokenSummary(
                                prompt = null,
                                contextString = null,
                                historyTurns = conversationHistory.value,
                                contextLength = noContextPreset?.runtime?.contextLength ?: 0,
                                maxTokens = noContextPreset?.runtime?.maxTokens ?: 0,
                                truncated = false
                            )
                    )
                    return@launch
                }

                // Prompt context budget: keep the top-ranked chunks only and cap each
                // one, so prefill stays small. [chunks] itself is untouched - citations,
                // SOURCES>>> and the UI still see every retrieved chunk.
                val promptChunks = chunks.take(MAX_PROMPT_CHUNKS)
                val droppedChunks = chunks.drop(MAX_PROMPT_CHUNKS)
                if (droppedChunks.isNotEmpty()) {
                    Log.d(
                        DIAG,
                        "gen[budget] droppedSources=[${droppedChunks.joinToString(",") { "${it.documentName}#p${it.pageNumber}" }}]"
                    )
                }

                // Convert the kept chunks into a single formatted String.
                val contextString = promptChunks.joinToString(separator = "\n\n---\n\n") { chunk ->
                    "Document: ${chunk.documentName}, Page: ${chunk.pageNumber}\n" +
                        capChunk(chunk.content)
                }

                // Pass ONLY the original question to the prompt. Earlier turns are
                // added inside buildPrompt as the recent-conversation block, which
                // is used solely to resolve references - never for retrieval.
                val prompt = buildPrompt(q, contextString, conversationHistory.value)
                val diagAfterPrompt = SystemClock.elapsedRealtime()

                // Prompt size, estimated tokens and context headroom.
                val preset = modelManager.selectPreset()
                val contextLength = preset?.runtime?.contextLength ?: 0
                val maxTokens = preset?.runtime?.maxTokens ?: 0
                val promptTokens = prompt.length / 4
                val truncated = contextLength in 1 until promptTokens
                diagPromptChars = prompt.length
                diagContextChars = contextString.length
                diagContextLength = contextLength
                diagMaxTokens = maxTokens
                diagTruncated = truncated
                Log.d(
                    DIAG,
                    "prompt chars=${prompt.length} estTokens=$promptTokens contextChars=${contextString.length} contextLength=$contextLength maxTokens=$maxTokens headroomTokens=${contextLength - promptTokens} headroomAfterOutput=${contextLength - promptTokens - maxTokens} tier=${preset?.tier ?: "none"} historyTurns=${conversationHistory.value.size} chunks=${chunks.size} retrievalMs=${diagAfterRetrieval - diagStart} buildMs=${diagAfterPrompt - diagAfterRetrieval}"
                )
                Log.d(
                    DIAG,
                    "gen[budget] retrieved=${chunks.size} kept=${promptChunks.size} dropped=${droppedChunks.size} contextChars=${contextString.length} contextTokens=${contextString.length / 4} promptTokens=$promptTokens maxTokens=$maxTokens"
                )

                // TEMPORARY diagnostic logging (remove before release).
                // Split into <=3000-char lines so logcat never truncates it.
                prompt.chunked(3000).forEach { Log.i(TAG, "PROMPT>>> $it") }

                // Full prompt text, chunked so logcat never truncates a line.
                val promptParts = prompt.chunked(PROMPT_DIAG_CHUNK)
                promptParts.forEachIndexed { index, part ->
                    Log.d(DIAG, "prompt[${index + 1}/${promptParts.size}] $part")
                }

                val citations = chunks.map { Citation(it.documentName, it.pageNumber) }
                // Publish the retrieved context right away so the UI can show
                // it while the answer streams.
                _responseState.value = ResponseState.Generating(q, "", chunks)
                val answer = StringBuilder()
                Log.i(TAG, "generation started: '$q' (context chunks: ${chunks.size})")
                Log.i(TAG, "SOURCES>>> " + chunks.joinToString { "${it.documentName} p.${it.pageNumber}" })
                val diagGenStart = SystemClock.elapsedRealtime()
                val diagGenStartWall = System.currentTimeMillis()
                var ttftMs = -1L
                var emittedPieces = 0
                llmEngine.generate(prompt) { piece ->
                    if (piece.isNotEmpty()) {
                        if (ttftMs < 0L) ttftMs = SystemClock.elapsedRealtime() - diagGenStart
                        emittedPieces++
                    }
                    answer.append(piece)
                    _responseState.value =
                        ResponseState.Generating(q, answer.toString(), chunks)
                }
                val diagGenMs = SystemClock.elapsedRealtime() - diagGenStart
                // A blank generation (the engine emitted no tokens at all) is not an
                // answer: publish the exact fallback the abstention rule asks for
                // instead of an empty reply, so the screen and the transcript agree.
                val answerText = answer.toString().ifBlank { FALLBACK_ANSWER }
                val outChars = answerText.length
                val outTokens = outChars / 4
                val fallbackTriggered = isFallbackAnswer(answerText)
                val tokPerSec = if (diagGenMs > 0) outTokens * 1000.0 / diagGenMs else 0.0
                val tokPerSecText = "%.1f".format(tokPerSec)
                _responseState.value = ResponseState.Completed(q, answerText, citations, chunks)
                Log.d(
                    DIAG,
                    "generation startWall=$diagGenStartWall endWall=${System.currentTimeMillis()} durationMs=$diagGenMs chars=$outChars estTokens=$outTokens estTokPerSec=$tokPerSecText citations=${citations.size} fallback=$fallbackTriggered streamedChars=${answer.length} stageTotalMs=${SystemClock.elapsedRealtime() - diagStart}"
                )
                val stopReason = llmEngine.lastStopReason
                val engineError = llmEngine.lastError
                Log.d(
                    DIAG,
                    "gen[telemetry] stopReason=$stopReason stopReasonSource=engine(LlmEngine.lastStopReason) ttftMs=$ttftMs durationMs=$diagGenMs pieces=$emittedPieces enginePieces=${llmEngine.lastEmittedPieces} engineError=${engineError ?: "none"} outChars=$outChars outTokens=$outTokens estTokPerSec=$tokPerSecText citations=${citations.size}"
                )
                Log.d(
                    DIAG,
                    "gen[tokens] ${promptTokenSummary(prompt, contextString, conversationHistory.value, contextLength, maxTokens, truncated)}"
                )
                if (fallbackTriggered) {
                    Log.d(
                        DIAG,
                        "gen[fallback] fallbackReason=${fallbackReasonCode(stopReason, truncated, fallbackTriggered)} " +
                            "stopReason=$stopReason ttftMs=$ttftMs engineError=${engineError ?: "none"} " +
                            promptTokenSummary(prompt, contextString, conversationHistory.value, contextLength, maxTokens, truncated)
                    )
                }

                // Persist completed Q&A turn to local SQLite for offline review
                viewModelScope.launch {
                    try {
                        val firstChunk = chunks.firstOrNull()
                        chatHistoryDao.insert(
                            ChatHistoryEntity(
                                question = q,
                                answer = answerText,
                                documentName = firstChunk?.documentName,
                                pageNumber = firstChunk?.pageNumber
                            )
                        )
                    } catch (e: Exception) {
                        Log.w(TAG, "Failed to persist chat history: ${e.message}")
                    }
                }

                // Append the finished exchange to the rolling transcript and keep
                // only the last MAX_HISTORY_TURNS turns (in-memory, not persisted).
                // Refusal turns are skipped: replaying one would make a follow-up
                // question echo the refusal instead of answering from fresh context.
                if (!isFallbackAnswer(answerText)) {
                    val turn = ChatTurn(
                        question = q,
                        answer = answerText.take(MAX_HISTORY_ANSWER_CHARS),
                        citations = citations,
                        contextChunks = chunks,
                    )
                    _conversationHistory.value =
                        (_conversationHistory.value + turn).takeLast(MAX_HISTORY_TURNS)
                }

                Log.i(TAG, "generation complete (${answer.length} chars, ${citations.size} citations)")
            } catch (c: CancellationException) {
                // Coroutine cancelled mid-generation (e.g., ViewModel cleared).
                // Rethrow so cancellation completes silently - no Error state.
                throw c
            } catch (t: Throwable) {
                Log.e(TAG, "generation failed: ${t.javaClass.simpleName}: ${t.message}")
                val promptTokensAtFallback =
                    if (diagPromptChars < 0) "not-built" else "${diagPromptChars / 4}(est)"
                val contextTokensAtFallback =
                    if (diagContextChars < 0) "none" else "${diagContextChars / 4}(est)"
                val historyTokensAtFallback =
                    conversationHistory.value.sumOf { it.question.length + it.answer.length } / 4
                Log.d(
                    DIAG,
                    "gen[fallback] fallbackReason=$FALLBACK_REASON_RUNNER_ERROR detail=${t.javaClass.simpleName} state=error " +
                        "promptTokens=$promptTokensAtFallback historyTokens=$historyTokensAtFallback(est) " +
                        "contextTokens=$contextTokensAtFallback maxTokens=$diagMaxTokens " +
                        "contextLength=$diagContextLength truncated=${if (diagTruncated) "yes" else "no"}"
                )
                _responseState.value = ResponseState.Error(t.message ?: "Generation failed")
            }
        }
    }

    private suspend fun retrieveContext(query: String): List<DocumentChunk> = try {
        documentRepository.searchHybrid(query, MAX_CONTEXT_CHUNKS)
    } catch (c: CancellationException) {
        // The send coroutine was cancelled while retrieving context (e.g.,
        // ViewModel cleared). Rethrow - this is not a retrieval failure.
        throw c
    } catch (t: Throwable) {
        // Retrieval failure must not crash generation - answer without context.
        Log.w(TAG, "context retrieval failed, answering without context: ${t.message}")
        emptyList()
    }

    /**
     * Builds the generation prompt with attention-first ordering:
     *
     * 1. The pack's `role_persona`, the universal grounding/guardrail rules and,
     *    when the active pack ships them, its `domain_rules` - the blocks the
     *    model must attend to first.
     * 2. The compact recent-conversation block, used only to resolve pronouns and
     *    references such as "it" or "the above".
     * 3. `Question:` and `Context:` kept adjacent at the very bottom, so the
     *    retrieved passages are the last thing the model reads before generating.
     *
     * Every domain-specific instruction comes from the content pack, so this
     * method stays free of subject-specific wording.
     */
    private fun buildPrompt(query: String, context: String, history: List<ChatTurn>): String {
        val manifest = _packManifest.value

        // Pack-provided guidance (empty when the pack ships none).
        val domainRules = manifest.domainRules.trim()
        val domainRulesBlock = if (domainRules.isEmpty()) "" else "Domain rules:\n$domainRules\n\n"

        // Refusal turns never reach the prompt: replaying one would make the
        // model echo the earlier refusal instead of answering the new question.
        val usableHistory = history.filter { !isFallbackAnswer(it.answer) }
        val historyBlock = if (usableHistory.isEmpty()) "" else {
            "Recent conversation (reference only - resolve pronouns and references " +
                "such as \"it\" or \"the above\" here; never repeat or copy these " +
                "earlier answers, and still answer strictly from the Context):\n" +
                usableHistory.joinToString("\n") {
                    "User: ${it.question}\nAssistant: ${it.answer}"
                } + "\n\n"
        }

        // Top of the prompt: persona plus the universal grounding/guardrail rules.
        // Kept in its own template so interpolated pack text cannot disturb the
        // indentation of the instruction block.
        val instructions = """
            ${manifest.rolePersona}

            Grounding and guardrails (always apply):
            1. Answer using ONLY the provided Context - never assume, extrapolate, or use outside knowledge.
            2. Give a direct answer in the first sentence with no preamble, using only names, titles, and numbers from the Context - never invent a number.
            3. If the answer is not clearly supported by the Context, or if the Context is about a different Act, section, or rule than asked, or does not contain the specific Act or section asked, reply with exactly "$FALLBACK_ANSWER" and nothing else.
        """.trimIndent()

        // Middle: recent conversation. Bottom: Question and Context adjacent.
        return instructions + "\n\n" + domainRulesBlock + historyBlock +
            "Question: " + query + "\n\nContext:\n" + context
    }

    /**
     * True when [answer] is a refusal: the grounding fallback, a blank reply, or a
     * fallback sentence followed by extra wording. Comparison ignores case, quotes,
     * markdown emphasis, punctuation and whitespace, so a refusal - however the
     * model formats it - can never leak into the rolling transcript and be echoed
     * by a follow-up question.
     */
    /**
     * Diagnostics only: token/size summary of the prompt, its context block and the
     * recent history. `com.llamatik`'s LlamaBridge exposes no tokenizer, usage or
     * truncation report (verified against library-android:1.10.1), so every count is
     * derived: ~chars / 4, and `truncated` compares that estimate with the preset's
     * contextLength. `fedTokens` is what the model can actually attend to.
     */
    /**
     * Prompt budget cap for one chunk: keeps at most [maxChars] characters, trimming
     * only the END of the chunk. Content at or under [maxChars] is returned unchanged
     * and the start of a chunk is never touched. The cut prefers the last real
     * sentence terminator (`.`/`!`/`?`) inside the trailing [SENTENCE_LOOKBACK_CHARS]
     * window, skipping periods that belong to abbreviations or initials; when the
     * window holds no sentence end it falls back to the last whitespace at or before
     * [maxChars] so the prompt never ends mid-word, and only hard-cuts at [maxChars]
     * when the window has no whitespace at all. Trailing whitespace is trimmed. Only
     * what is sent to the model changes - stored and displayed chunk text is
     * untouched.
     */
    private fun capChunk(content: String, maxChars: Int = MAX_CHUNK_PROMPT_CHARS): String {
        if (content.length <= maxChars) return content
        val window = content.substring(0, maxChars)
        val lookbackStart = (maxChars - SENTENCE_LOOKBACK_CHARS).coerceAtLeast(0)
        for (index in maxChars - 1 downTo lookbackStart) {
            val c = window[index]
            if ((c == '.' || c == '!' || c == '?') && !isAbbreviationDot(window, index)) {
                return window.substring(0, index + 1).trimEnd()
            }
        }
        // No sentence end inside the lookback window: end at the last whitespace so
        // the prompt never stops mid-word ("rep" / "oration"), and hard-cut only when
        // the window has no whitespace at all.
        val lastWhitespace = window.indexOfLast { it == ' ' || it == '\n' }
        return if (lastWhitespace < 0) window.trimEnd() else window.substring(0, lastWhitespace).trimEnd()
    }

    /**
     * True when the '.' at [dotIndex] in [text] belongs to an abbreviation or an
     * initial and therefore is not a sentence end. Recognises the usual short forms
     * (Sec., Art., No., Rs., Sub., Cl., etc., vs., ...) plus dotted initialisms
     * ("e.g", "i.e", "U.S.A") and single-letter initials ("A."). The short-form list
     * stays local to this helper so nothing else in the class changes.
     */
    private fun isAbbreviationDot(text: String, dotIndex: Int): Boolean {
        if (dotIndex !in text.indices || text[dotIndex] != '.') return false
        // Skip a run of dots ("...") so an ellipsis still counts as a sentence end.
        var tokenEnd = dotIndex
        while (tokenEnd > 0 && text[tokenEnd - 1] == '.') tokenEnd--
        var tokenStart = tokenEnd
        while (tokenStart > 0 &&
            (text[tokenStart - 1].isLetterOrDigit() || text[tokenStart - 1] == '.')
        ) {
            tokenStart--
        }
        val token = text.substring(tokenStart, tokenEnd)
        if (token.isEmpty()) return false
        // Single-letter initial ("A.") or dotted initialism ("e.g", "U.S.A").
        if (token.length == 1 && token[0].isLetter()) return true
        if (token.contains('.')) return true
        return when (token.lowercase()) {
            "sec", "sect", "art", "no", "rs", "sub", "cl", "etc", "vs", "e.g", "i.e",
            "mr", "mrs", "dr", "sr", "jr", "st", "cf", "pp", "vol", "ch", "fig", "para" -> true
            else -> false
        }
    }

    private fun promptTokenSummary(
        prompt: String?,
        contextString: String?,
        historyTurns: List<ChatTurn>,
        contextLength: Int,
        maxTokens: Int,
        truncated: Boolean,
    ): String {
        val promptTokens = (prompt?.length ?: 0) / 4
        val contextTokens = (contextString?.length ?: 0) / 4
        val historyTokens = historyTurns.sumOf { it.question.length + it.answer.length } / 4
        val fedTokens = if (truncated) contextLength else promptTokens
        val promptSource = if (prompt == null) "not-built" else "est"
        return "promptTokens=$promptTokens($promptSource) historyTokens=$historyTokens(est) " +
            "contextTokens=$contextTokens(est) maxTokens=$maxTokens contextLength=$contextLength " +
            "truncated=${if (truncated) "yes" else "no"} fedTokens=$fedTokens(est)"
    }

    /**
     * Diagnostics only: explicit code for why a fallback answer was produced, most
     * actionable cause first - runner error > memory trim > timeout > context
     * overflow > empty output > model refusal, else [FALLBACK_REASON_NONE].
     */
    private fun fallbackReasonCode(
        stopReason: String,
        truncated: Boolean,
        fallbackTriggered: Boolean,
    ): String = when {
        !fallbackTriggered -> FALLBACK_REASON_NONE
        stopReason == LlmEngine.STOP_ERROR -> FALLBACK_REASON_RUNNER_ERROR
        stopReason == LlmEngine.STOP_MEMORY_TRIM -> FALLBACK_REASON_MEMORY_TRIM
        stopReason == LlmEngine.STOP_TIMEOUT -> FALLBACK_REASON_TIMEOUT
        truncated -> FALLBACK_REASON_CONTEXT_OVERFLOW
        stopReason == LlmEngine.STOP_NO_TOKENS -> FALLBACK_REASON_EMPTY_OUTPUT
        else -> FALLBACK_REASON_MODEL_REFUSAL
    }

    private fun isFallbackAnswer(answer: String): Boolean {
        val normalized = normalizeForFallbackCheck(answer)
        if (normalized.isEmpty()) return true
        return normalized == FALLBACK_ANSWER_NORMALIZED ||
            normalized.startsWith("$FALLBACK_ANSWER_NORMALIZED ") ||
            (FALLBACK_CORE_NORMALIZED.isNotEmpty() && normalized.contains(FALLBACK_CORE_NORMALIZED))
    }
}

