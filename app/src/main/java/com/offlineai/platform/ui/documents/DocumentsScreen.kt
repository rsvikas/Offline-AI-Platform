package com.offlineai.platform.ui.documents

import androidx.compose.foundation.layout.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Folder
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

@Composable
fun DocumentsScreen(
    onNavigateToLibrary: () -> Unit = {},
    onSendQuestion: (String) -> Unit = {}
) {
    var question by remember { mutableStateOf("") }

    Column(modifier = Modifier.fillMaxSize().padding(16.dp)) {
        // Top bar: title + Library icon.
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Text(
                text = "Karnataka Property & Apartment Laws",
                style = MaterialTheme.typography.headlineMedium,
            )
            Spacer(modifier = Modifier.weight(1f))
            IconButton(onClick = onNavigateToLibrary) {
                Icon(Icons.Filled.Folder, contentDescription = "Document library")
            }
        }

        Spacer(modifier = Modifier.height(40.dp))

        // Central AI entry point: large text field + Send button.
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            OutlinedTextField(
                value = question,
                onValueChange = { question = it },
                label = {
                    Text("Ask a question about property, land, or apartments...")
                },
                singleLine = true,
                modifier = Modifier.weight(1f),
            )
            Button(
                onClick = {
                    if (question.isNotBlank()) {
                        onSendQuestion(question)
                        question = ""
                    }
                },
                modifier = Modifier.align(Alignment.Bottom),
            ) {
                Text("Send")
            }
        }
    }
}
