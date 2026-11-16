package com.offlineai.platform.ui.documents

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import com.offlineai.platform.core.database.entities.DocumentEntity

/**
 * Full list of loaded documents, shown on demand from the Library button on
 * the main screen. UI-only: it consumes the existing DocumentsViewModel
 * without modifying it.
 */
@Composable
fun DocumentListScreen(
    viewModel: DocumentsViewModel = hiltViewModel(),
    onBack: () -> Unit = {}
) {
    val uiState by viewModel.uiState.collectAsState()

    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton(onClick = onBack) { Text("Back") }
            Text(text = "Library", style = MaterialTheme.typography.headlineSmall)
        }

        val state = uiState
        when (state) {
            is DocumentsUiState.Documents -> {
                Text(
                    text = "${state.documents.size} documents",
                    style = MaterialTheme.typography.headlineSmall
                )
                LazyColumn(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    items(state.documents) { document -> DocumentItem(document) }
                }
            }
            is DocumentsUiState.Error -> {
                Text(
                    text = state.message,
                    style = MaterialTheme.typography.bodyLarge,
                    color = MaterialTheme.colorScheme.error
                )
            }
            is DocumentsUiState.Empty -> {
                Text(text = "No documents loaded.", style = MaterialTheme.typography.bodyLarge)
            }
            else -> {
                // Idle (or anything unexpected): show the spinner while the
                // ViewModel's document flow produces its first value.
                Box(
                    modifier = Modifier.fillMaxWidth(),
                    contentAlignment = Alignment.Center
                ) {
                    CircularProgressIndicator()
                }
            }
        }
    }
}

@Composable
private fun DocumentItem(document: DocumentEntity) {
    Card(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(12.dp)) {
            Text(text = document.name, style = MaterialTheme.typography.bodyLarge)
            Text(
                text = "${document.pageCount} pages",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant
            )
        }
    }
}