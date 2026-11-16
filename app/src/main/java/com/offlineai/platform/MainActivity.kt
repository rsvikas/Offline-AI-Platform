package com.offlineai.platform

import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import com.offlineai.platform.llm.LlmModelStatusBar
import com.offlineai.platform.ui.answer.AnswerScreen
import com.offlineai.platform.ui.documents.DocumentListScreen
import com.offlineai.platform.ui.documents.DocumentsScreen
import com.offlineai.platform.ui.documents.DocumentsViewModel
import dagger.hilt.android.AndroidEntryPoint

@AndroidEntryPoint
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            MaterialTheme {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background
                ) {
                    val navController = rememberNavController()
                    NavHost(
                        navController = navController,
                        startDestination = "documents",
                    ) {
                        composable("documents") {
                            Column(modifier = Modifier.fillMaxSize()) {
                                // LLM model download/progress section (does not touch the search UI)
                                LlmModelStatusBar()
                                DocumentsScreen(
                                    onSendQuestion = { question ->
                                        navController.navigate("answer/${Uri.encode(question)}")
                                    },
                                    onNavigateToLibrary = { navController.navigate("library") }
                                )
                            }
                        }
                        // On-demand full document list (Library screen).
                        composable("library") {
                            DocumentListScreen(onBack = { navController.popBackStack() })
                        }
                        // Route hosting the AI answer/chat screen with a question argument.
                        composable("answer/{question}") {
                            val question = it.arguments?.getString("question") ?: ""
                            AnswerScreen(
                                question = question,
                                onBack = { navController.popBackStack() }
                            )
                        }
                    }
                }
            }
        }
    }
}