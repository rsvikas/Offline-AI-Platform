from pathlib import Path

P = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\app\src\main\java\com\offlineai\platform\ui\documents\DocumentsScreen.kt")

CONTENT = '''package com.offlineai.platform.ui.documents

import android.widget.Toast
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Chat
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.offlineai.platform.core.database.entities.DocumentEntity
import com.offlineai.platform.core.document.engine.models.DocumentChunk

@Composable
fun DocumentsScreen(
    viewModel: DocumentsViewModel = hiltViewModel(),
    onNavigateToAnswer: () -> Unit = {},
    onNavigateToLibrary: () -> Unit = {}
) {
    val uiState by viewModel.uiState.collectAsState()
    val context = LocalContext.current

    val query by viewModel.query.collectAsState()

    LaunchedEffect(uiState) {
        val state = uiState
        if (state is DocumentsUiState.Error) {
            Toast.makeText(context, state.message, Toast.LENGTH_LONG).show()
        }
    }

    Box(modifier = Modifier.fillMaxSize()) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp)
        ) {
            // Search bar with the Library (on-demand document list) button at top right.
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                OutlinedTextField(
                    value = query,
                    onValueChange = viewModel::onQueryChanged,
                    label = { Text("Search documents") },
                    singleLine = true,
                    modifier = Modifier.weight(1f)
                )
                IconButton(onClick = onNavigateToLibrary) {
                    Icon(Icons.Filled.Folder, contentDescription = "Document library")
                }
            }

            val state = uiState
            if (query.isBlank()) {
                // Clean main screen: only the friendly hint (no document list).
                Box(
                    modifier = Modifier.fillMaxSize(),
                    contentAlignment = Alignment.Center
                ) {
                    Text(
                        text = "Type a question to search documents or ask the AI",
                        style = MaterialTheme.typography.bodyLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center
                    )
                }
            } else {
                when (state) {
                    is DocumentsUiState.Loading -> {
                        Box(
                            modifier = Modifier.fillMaxWidth(),
                            contentAlignment = Alignment.Center
                        ) {
                            CircularProgressIndicator()
                        }
                    }
                    is DocumentsUiState.Results -> {
                        Text(
                            text = "${state.results.size} results",
                            style = MaterialTheme.typography.headlineSmall
                        )
                        LazyColumn(
                            modifier = Modifier.weight(1f),
                            verticalArrangement = Arrangement.spacedBy(8.dp)
                        ) {
                            items(state.results) { chunk -> ChunkItem(chunk) }
                        }
                    }
                    is DocumentsUiState.Error -> {
                        Text(text = state.message, style = MaterialTheme.typography.bodyLarge)
                    }
                    else -> {
                        Text(text = "No results found", style = MaterialTheme.typography.bodyLarge)
                    }
                }
            }
        }

        // Floating Action Button: open the AI answer/chat screen.
        FloatingActionButton(
            onClick = onNavigateToAnswer,
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(16.dp),
        ) {
            Icon(Icons.Filled.Chat, contentDescription = "Ask AI")
        }
    }
}

@Composable
fun DocumentItem(document: DocumentEntity) {
    Card(
        modifier = Modifier.fillMaxWidth(),
        elevation = CardDefaults.cardElevation(defaultElevation = 4.dp)
    ) {
        Column(modifier = Modifier.padding(16.dp)) {
            Text(text = document.name, style = MaterialTheme.typography.titleMedium)
            Spacer(modifier = Modifier.height(8.dp))
            Text(text = "Pages: ${document.pageCount}", style = MaterialTheme.typography.bodySmall)
        }
    }
}

@Composable
fun ChunkItem(chunk: DocumentChunk) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp)) {
            Text(
                text = "${chunk.documentName}, page ${chunk.pageNumber}",
                style = MaterialTheme.typography.titleSmall
            )
            Spacer(modifier = Modifier.height(8.dp))
            Text(
                text = chunk.content,
                style = MaterialTheme.typography.bodySmall,
                maxLines = 4,
                overflow = TextOverflow.Ellipsis
            )
        }
    }
}
'''

with open(P, "w", encoding="utf-8", newline="") as f:
    f.write(CONTENT)

final = P.read_text(encoding="utf-8")
assert "Type a question to search documents or ask the AI" in final, "hint missing"
assert "Icons.Filled.Folder" in final, "library icon missing"
assert "onNavigateToLibrary" in final, "library param missing"
assert "DocumentItem(document)" in final, "DocumentItem missing"
assert "ChunkItem(chunk)" in final, "ChunkItem missing"
assert "Icons.Filled.Chat" in final, "ask-AI FAB missing"
assert final.count("{") == final.count("}"), "unbalanced braces"
print("DocumentsScreen.kt rewritten; braces balanced:", final.count("{"))