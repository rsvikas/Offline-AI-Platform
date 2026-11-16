package com.offlineai.platform.llm

import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offlineai.platform.core.database.DocumentRepository
import com.offlineai.platform.core.database.dao.ChatHistoryDao
import com.offlineai.platform.core.database.entities.ChatHistoryEntity
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import com.offlineai.platform.core.modelmanager.ModelManager
import dagger.hilt.android.lifecycle.HiltViewModel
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
    private val modelManager: ModelManager,
    private val llmEngine: LlmEngine,
    private val documentRepository: DocumentRepository,
    private val chatHistoryDao: ChatHistoryDao,
) : ViewModel() {

    companion object {
        private const val TAG = "LlmViewModel"
        private const val MAX_CONTEXT_CHUNKS = 5
        private const val MAX_CHUNK_CHARS = 600

        /** Number of previous turns kept in the rolling in-memory transcript. */
        private const val MAX_HISTORY_TURNS = 2

        /** Answers stored in the transcript are truncated to this length. */
        private const val MAX_HISTORY_ANSWER_CHARS = 400

        /** Fallback answer; turns that produced it are not fed back as history. */
        private const val FALLBACK_ANSWER = "I cannot find the answer in the documents."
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
     * Exposed read-only so the answer screen can render the conversation.
     */
    private val _conversationHistory = MutableStateFlow<List<ChatTurn>>(emptyList())
    val conversationHistory: StateFlow<List<ChatTurn>> = _conversationHistory.asStateFlow()

    init {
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
     * Retrieval uses only the current question, while the prompt receives the
     * previous QUESTIONS - never the previous answers, which the model would
     * otherwise copy verbatim.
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
            try {
                _responseState.value = ResponseState.Generating(q, "")

                // Retrieval uses ONLY the current question. Expanding the query with
                // the previous question made a NEW question inherit the previous
                // topic's documents - asking "who approves the building plan
                // sanction" after an apartment question retrieved the apartment
                // rules instead of the building bye-laws. Reference resolution is
                // the model's job, and it gets that from the Previous questions
                // block in the prompt.
                val chunks = retrieveContext(q)

        // GUARD: If no documents were retrieved, fail early without LLM generation
        if (chunks.isEmpty()) {
            _responseState.value = ResponseState.Completed(q, "I cannot find the answer in the documents.", emptyList())
            return@launch
        }

        // Convert the list of chunks into a single formatted String for the LLM
                val contextString = chunks.joinToString(separator = "\n\n---\n\n") { chunk ->
                    "Document: ${chunk.documentName}, Page: ${chunk.pageNumber}\n${chunk.content}"
                }

                // Pass ONLY the original question to the prompt; earlier turns are
                // added inside buildPrompt as the "Previous questions:" block.
                val prompt = buildPrompt(q, contextString, conversationHistory.value)

                // TEMPORARY diagnostic logging (remove before release).
                // Split into <=3000-char lines so logcat never truncates it.
                prompt.chunked(3000).forEach { Log.i(TAG, "PROMPT>>> $it") }

                val citations = chunks.map { Citation(it.documentName, it.pageNumber) }
                // Publish the retrieved context right away so the UI can show
                // it while the answer streams.
                _responseState.value = ResponseState.Generating(q, "", chunks)
                val answer = StringBuilder()
                Log.i(TAG, "generation started: '$q' (context chunks: ${chunks.size})")
                Log.i(TAG, "SOURCES>>> " + chunks.joinToString { "${it.documentName} p.${it.pageNumber}" })
                llmEngine.generate(prompt) { piece ->
                    answer.append(piece)
                    _responseState.value =
                        ResponseState.Generating(q, answer.toString(), chunks)
                }
                _responseState.value =
                    ResponseState.Completed(q, answer.toString(), citations, chunks)

                // Persist completed Q&A turn to local SQLite for offline review
                viewModelScope.launch {
                    try {
                        val firstChunk = chunks.firstOrNull()
                        chatHistoryDao.insert(
                            ChatHistoryEntity(
                                question = q,
                                answer = answer.toString(),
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
                val turn = ChatTurn(
                    question = q,
                    answer = answer.toString().take(MAX_HISTORY_ANSWER_CHARS),
                    citations = citations,
                    contextChunks = chunks,
                )
                _conversationHistory.value =
                    (_conversationHistory.value + turn).takeLast(MAX_HISTORY_TURNS)

                Log.i(TAG, "generation complete (${answer.length} chars, ${citations.size} citations)")
            } catch (c: CancellationException) {
                // Coroutine cancelled mid-generation (e.g., ViewModel cleared).
                // Rethrow so cancellation completes silently - no Error state.
                throw c
            } catch (t: Throwable) {
                Log.e(TAG, "generation failed: ${t.javaClass.simpleName}: ${t.message}")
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

    private fun buildPrompt(query: String, context: String, history: List<ChatTurn>): String {
        val historyBlock = if (history.isEmpty()) "" else {
            "Previous questions (use only to resolve references in the current question):\n" +
            history.joinToString("\n") { "User: ${it.question}" } + "\n\n"
        }

        return """
            You are a precise legal assistant answering questions about Indian law from the user's documents.
            Answer ONLY from the provided context passages.

            Rules:
            1. Answer in the first sentence. No preamble, no "Based on the context", no restating the question.
            2. Use the EXACT name of the authority, body, board, committee, association or officer as written in the context (for example "Planning Authority", "Competent Authority", "Deputy Commissioner", "Association of Apartment Owners"). NEVER replace a specific name with a vague phrase such as "local body", "the authorities", "the government" or "the department".
            3. If the question asks which body, who approves, who sanctions, who registers, who grants or who is responsible, the first sentence MUST name that body exactly as it is written in the context.
            4. Copy key statutory wording verbatim from the context whenever it identifies who holds the power or duty. Do not paraphrase or summarise it.
            5. Answer what was actually asked. If the question asks "how", describe the procedure or steps. Do not restate the answer to an earlier question.
            6. Do not cut off sentences. Always finish every thought completely.
            7. If the context does not contain the answer, reply exactly: "I cannot find the answer in the documents."
            8. Use simple, professional language. If the question is asked in another language, answer in that same language.
            9. Keep the answer under 110 words unless the user asks for more detail.
            10. If the current question refers to an earlier question (for example "it", "that association", "the above"), resolve the reference using the Previous questions block and the Context passages. Then answer ONLY from the Context passages. Never repeat the wording of an earlier answer.

            $historyBlock
            Question: $query

            Context:
            $context
        """.trimIndent()
    }
}

