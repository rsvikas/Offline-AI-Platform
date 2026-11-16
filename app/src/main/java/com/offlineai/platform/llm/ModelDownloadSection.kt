package com.offlineai.platform.llm

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle

/**
 * Small status bar shown above the search UI while the LLM model downloads.
 * It never modifies the search screen itself.
 */
@Composable
fun LlmModelStatusBar(viewModel: ModelDownloadViewModel = hiltViewModel()) {
    val state by viewModel.uiState.collectAsStateWithLifecycle()
    when (val s = state) {
        is ModelDownloadViewModel.UiState.Downloading -> Column(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp)
        ) {
            Text(
                text = "Downloading LLM model: ${s.percent}%",
                style = MaterialTheme.typography.labelMedium,
            )
            LinearProgressIndicator(
                progress = s.percent / 100f,
                modifier = Modifier.fillMaxWidth(),
            )
        }
        ModelDownloadViewModel.UiState.Ready -> Text(
            text = "LLM model ready",
            style = MaterialTheme.typography.labelMedium,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
        )
        is ModelDownloadViewModel.UiState.Failed -> Text(
            text = "LLM download failed: ${s.message}",
            style = MaterialTheme.typography.labelMedium,
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
        )
        else -> {}
    }
}