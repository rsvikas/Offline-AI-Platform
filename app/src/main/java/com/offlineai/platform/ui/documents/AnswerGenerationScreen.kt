package com.offlineai.platform.ui.documents

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.offlineai.platform.core.document.engine.llm.LlmResponseState

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AnswerGenerationScreen(
    viewModel: DocumentsViewModel = hiltViewModel(),
    onBack: () -> Unit = {}
) {
    val query by viewModel.answerQuery.collectAsState()
    val responseState by viewModel.answerState.collectAsState()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            TextButton(onClick = onBack) { Text("Back") }
            Text(text = "Answer Generator", style = MaterialTheme.typography.headlineSmall)
        }

        OutlinedTextField(
            value = query,
            onValueChange = { viewModel.onAnswerQueryChanged(it) },
            label = { Text("Ask a legal question") },
            maxLines = 3,
            modifier = Modifier.fillMaxWidth(),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send)
        )

        Button(
            onClick = { viewModel.generateAnswer() },
            modifier = Modifier.align(Alignment.End)
        ) {
            Text("Generate Answer")
        }

        when (val state = responseState) {
            is LlmResponseState.Idle -> {
                Text(
                    text = "Enter a question and click generate to get an answer with citations",
                    style = MaterialTheme.typography.bodyLarge
                )
            }
            is LlmResponseState.RetrievingContext, is LlmResponseState.GeneratingTokens -> {
                Box(modifier = Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator()
                }
            }
            is LlmResponseState.Completed -> {
                Text(text = state.answer, style = MaterialTheme.typography.bodyLarge)
            }
            is LlmResponseState.Error -> {
                Text(text = state.message, style = MaterialTheme.typography.bodyLarge)
            }
        }
    }
}
