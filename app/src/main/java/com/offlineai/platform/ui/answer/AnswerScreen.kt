package com.offlineai.platform.ui.answer

import android.app.Activity
import android.view.WindowManager
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.offlineai.platform.core.document.engine.models.DocumentChunk
import com.offlineai.platform.llm.Citation
import com.offlineai.platform.llm.LlmViewModel
import kotlinx.coroutines.delay

@Composable
fun AnswerScreen(
    viewModel: LlmViewModel = hiltViewModel(),
    question: String = "",
    onBack: () -> Unit = {},
) {
    val state by viewModel.responseState.collectAsStateWithLifecycle()
    val draftQuestion by viewModel.draftQuestion.collectAsStateWithLifecycle()
    val manifest by viewModel.packManifest.collectAsStateWithLifecycle()
    var showContext by remember { mutableStateOf(false) }
    val scrollState = rememberScrollState()

    val context = LocalContext.current
    LaunchedEffect(Unit) {
        val window = (context as? Activity)?.window
        window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    }

    LaunchedEffect(question) {
        if (question.isNotBlank()) {
            viewModel.send(question)
        }
    }

    var loadingStep by remember { mutableStateOf(0) }
    LaunchedEffect(Unit) {
        while (true) {
            delay(4000)
            loadingStep = (loadingStep + 1) % 3
        }
    }

    val streamedText = (state as? LlmViewModel.ResponseState.Generating)?.text.orEmpty()
    LaunchedEffect(streamedText) {
        if (streamedText.isNotEmpty()) {
            scrollState.scrollTo(scrollState.maxValue)
        }
    }

    val statusMessages = listOf(
        "Searching your documents...",
        "Reading relevant sections...",
        "Drafting answer on device..."
    )

    val isBusy = state is LlmViewModel.ResponseState.Generating ||
        state is LlmViewModel.ResponseState.Downloading

    Surface(
        modifier = Modifier.fillMaxSize(),
        color = MaterialTheme.colorScheme.background,
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .imePadding()
                .padding(16.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                TextButton(onClick = onBack) {
                    Text("Back")
                }
                Spacer(modifier = Modifier.width(8.dp))
                Text(
                    text = manifest.displayName,
                    style = MaterialTheme.typography.titleLarge,
                )
            }

            Spacer(modifier = Modifier.height(8.dp))

            Column(
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .verticalScroll(scrollState),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                when (val s = state) {
                    is LlmViewModel.ResponseState.Idle -> {
                        if (manifest.sampleQuestions.isEmpty()) {
                            Text(
                                text = "Ask a question about your documents.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        } else {
                            Text(
                                text = "Try a sample question:",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            manifest.sampleQuestions.forEach { sample ->
                                TextButton(onClick = { viewModel.send(sample) }) {
                                    Text(sample)
                                }
                            }
                        }
                    }

                    is LlmViewModel.ResponseState.Downloading -> {
                        Text(
                            text = "Downloading model... ${s.percent}%",
                            style = MaterialTheme.typography.titleMedium,
                        )
                        LinearProgressIndicator(
                            progress = (s.percent.coerceIn(0, 100)) / 100f,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    is LlmViewModel.ResponseState.Generating -> {
                        Text(
                            text = s.question,
                            style = MaterialTheme.typography.titleMedium,
                        )

                        if (s.contextChunks.isNotEmpty()) {
                            TextButton(onClick = { showContext = !showContext }) {
                                Text(if (showContext) "Hide Sources (${s.contextChunks.size})" else "Show Sources (${s.contextChunks.size})")
                            }
                            if (showContext) {
                                RetrievedContextSection(s.contextChunks)
                            }
                        }

                        if (s.text.isBlank()) {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(12.dp),
                            ) {
                                CircularProgressIndicator(modifier = Modifier.size(20.dp))
                                Text(
                                    text = statusMessages[loadingStep],
                                    style = MaterialTheme.typography.bodyMedium,
                                )
                            }
                            Text(
                                text = "Generating locally. This may take up to 60 seconds to keep your data 100% private on your device.",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        } else {
                            Text(
                                text = s.text,
                                style = MaterialTheme.typography.bodyLarge,
                            )
                        }
                    }

                    is LlmViewModel.ResponseState.Completed -> {
                        Text(
                            text = s.question,
                            style = MaterialTheme.typography.titleMedium,
                        )

                        if (s.contextChunks.isNotEmpty()) {
                            TextButton(onClick = { showContext = !showContext }) {
                                Text(if (showContext) "Hide Sources (${s.contextChunks.size})" else "Show Sources (${s.contextChunks.size})")
                            }
                            if (showContext) {
                                RetrievedContextSection(s.contextChunks)
                            }
                        }

                        Text(
                            text = s.answer,
                            style = MaterialTheme.typography.bodyLarge,
                        )

                        if (s.citations.isNotEmpty()) {
                            Spacer(modifier = Modifier.height(8.dp))
                            Text(
                                text = "Source Citations",
                                style = MaterialTheme.typography.titleMedium,
                            )
                            s.citations.distinct().forEach { citation ->
                                CitationItem(citation)
                            }
                        }
                    }

                    is LlmViewModel.ResponseState.Error -> {
                        Card(modifier = Modifier.fillMaxWidth()) {
                            Text(
                                text = s.message,
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.error,
                                modifier = Modifier.padding(12.dp),
                            )
                        }
                    }
                }
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(top = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = draftQuestion,
                    onValueChange = viewModel::onQuestionChanged,
                    placeholder = { Text("Ask a follow-up question...") },
                    singleLine = true,
                    enabled = !isBusy,
                    modifier = Modifier.weight(1f),
                    keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                    keyboardActions = KeyboardActions(
                        onSend = {
                            if (draftQuestion.isNotBlank() && !isBusy) {
                                val q = draftQuestion
                                viewModel.onQuestionChanged("")
                                viewModel.send(q)
                            }
                        }
                    ),
                )
                Button(
                    onClick = {
                        val q = draftQuestion
                        viewModel.onQuestionChanged("")
                        viewModel.send(q)
                    },
                    enabled = draftQuestion.isNotBlank() && !isBusy,
                ) {
                    Text("Send")
                }
            }
        }
    }
}

@Composable
private fun RetrievedContextSection(chunks: List<DocumentChunk>) {
    Text(
        text = "Retrieved Context",
        style = MaterialTheme.typography.titleSmall,
    )
    chunks.forEach { chunk -> ContextChunkItem(chunk) }
}

@Composable
private fun ContextChunkItem(chunk: DocumentChunk) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(
                text = "${chunk.documentName}, page ${chunk.pageNumber}",
                style = MaterialTheme.typography.titleSmall,
            )
            Spacer(modifier = Modifier.size(4.dp))
            Text(
                text = chunk.content,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 3,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun CitationItem(citation: Citation) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(
                text = citation.documentName,
                style = MaterialTheme.typography.titleSmall,
            )
            Text(
                text = "Page ${citation.pageNumber}",
                style = MaterialTheme.typography.bodySmall,
            )
        }
    }
}

