package com.offlineai.platform.app.ui.screen

import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import com.offlineai.platform.app.ui.component.DocumentListItem
import com.offlineai.platform.app.ui.component.EmptyState
import com.offlineai.platform.app.viewmodel.DocumentsViewModel
import com.offlineai.platform.core.documentengine.DocumentInfo
import com.offlineai.platform.core.documentengine.KnowledgeStats

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DocumentsScreen(
    viewModel: DocumentsViewModel = hiltViewModel()
) {
    val context = LocalContext.current
    val documents by viewModel.documents.collectAsState()
    val stats by viewModel.stats.collectAsState()
    val isLoading by viewModel.isLoading.collectAsState()
    val searchTerm by viewModel.searchTerm.collectAsState()

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Documents") },
                actions = {
                    IconButton(onClick = { /* Refresh */ }) {
                        Icon(Icons.Default.Search, contentDescription = "Search")
                    }
                }
            )
        }
    ) { paddingValues ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(paddingValues)
                .padding(16.dp)
        ) {
            stats?.let {
                DocumentStatsCard(stats = it)
                Spacer(modifier = Modifier.height(16.dp))
            }

            SearchBarComponent(searchTerm = searchTerm, onSearch = { viewModel.setSearchTerm(it) })

            Spacer(modifier = Modifier.height(16.dp))

            when {
                isLoading -> {
                    Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator()
                    }
                }
                documents.isEmpty() -> {
                    EmptyState(
                        title = "No documents found",
                        subtitle = "Try searching for a different keyword"
                    )
                }
                else -> {
                    DocumentList(
                        documents = documents,
                        onItemClick = { document ->
                            Toast.makeText(context, "Opening: ${document.name}", Toast.LENGTH_SHORT).show()
                        }
                    )
                }
            }
        }
    }
}

@Composable
fun DocumentStatsCard(stats: KnowledgeStats) {
    Row(
        modifier = Modifier.fillMaxWidth().padding(8.dp),
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        StatCard(title = "Documents", value = stats.totalDocs.toString())
        StatCard(title = "Pages", value = stats.totalPages.toString())
        StatCard(title = "Chunks", value = stats.totalChunks.toString())
    }
}

@Composable
fun StatCard(title: String, value: String) {
    Column(modifier = Modifier.padding(8.dp)) {
        Text(text = value, style = TextStyle(fontSize = 20.sp))
        Text(text = title, style = TextStyle(fontSize = 14.sp))
    }
}

@Composable
fun SearchBarComponent(searchTerm: String, onSearch: (String) -> Unit) {
    var searchQuery by remember { mutableStateOf(searchTerm) }
    
    OutlinedTextField(
        value = searchQuery,
        onValueChange = { 
            searchQuery = it
            onSearch(it)
        },
        label = { Text("Search documents...") },
        leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
        keyboardOptions = KeyboardOptions(
            keyboardType = KeyboardType.Text,
            imeAction = ImeAction.Search
        ),
        modifier = Modifier.fillMaxWidth()
    )
}

@Composable
fun DocumentList(
    documents: List<DocumentInfo>,
    onItemClick: (DocumentInfo) -> Unit
) {
    LazyColumn(
        contentPadding = PaddingValues(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        items(documents) { document ->
            DocumentListItem(
                document = document,
                onClick = { onItemClick(document) }
            )
        }
    }
}