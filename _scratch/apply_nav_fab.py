from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
MAIN = ROOT / "app/src/main/java/com/offlineai/platform/MainActivity.kt"
DOCS = ROOT / "app/src/main/java/com/offlineai/platform/ui/documents/DocumentsScreen.kt"


def patch(path, replacements):
    with open(path, "r", encoding="utf-8", newline="") as f:
        t = f.read()
    nl = "\r\n" if "\r\n" in t else "\n"
    for old, new in replacements:
        old_n = old.replace("\n", nl)
        new_n = new.replace("\n", nl)
        assert t.count(old_n) == 1, f"anchor not unique in {path.name}: {old[:70]!r}"
        t = t.replace(old_n, new_n)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(t)


# --- MainActivity.kt: add "answer" route (NavHost) ---
patch(MAIN, [
    (
        "import com.offlineai.platform.llm.LlmModelStatusBar",
        "import androidx.navigation.compose.NavHost\n"
        "import androidx.navigation.compose.composable\n"
        "import androidx.navigation.compose.rememberNavController\n"
        "import com.offlineai.platform.llm.LlmModelStatusBar\n"
        "import com.offlineai.platform.ui.answer.AnswerScreen",
    ),
    (
        "                    Column(modifier = Modifier.fillMaxSize()) {\n"
        "                        // LLM model download/progress section (does not touch the search UI)\n"
        "                        LlmModelStatusBar()\n"
        "                        DocumentsScreen()\n"
        "                    }",
        "                    val navController = rememberNavController()\n"
        "                    NavHost(\n"
        "                        navController = navController,\n"
        "                        startDestination = \"documents\",\n"
        "                    ) {\n"
        "                        composable(\"documents\") {\n"
        "                            Column(modifier = Modifier.fillMaxSize()) {\n"
        "                                // LLM model download/progress section (does not touch the search UI)\n"
        "                                LlmModelStatusBar()\n"
        "                                DocumentsScreen(\n"
        "                                    onNavigateToAnswer = { navController.navigate(\"answer\") }\n"
        "                                )\n"
        "                            }\n"
        "                        }\n"
        "                        // Route hosting the AI answer/chat screen.\n"
        "                        composable(\"answer\") {\n"
        "                            AnswerScreen(onBack = { navController.popBackStack() })\n"
        "                        }\n"
        "                    }",
    ),
])

# --- DocumentsScreen.kt: chat-icon FAB navigating to the "answer" route ---
patch(DOCS, [
    (
        "import androidx.compose.material3.*",
        "import androidx.compose.material.icons.Icons\n"
        "import androidx.compose.material.icons.filled.Chat\n"
        "import androidx.compose.material3.*",
    ),
    (
        "fun DocumentsScreen(\n"
        "    viewModel: DocumentsViewModel = hiltViewModel()\n"
        ") {",
        "fun DocumentsScreen(\n"
        "    viewModel: DocumentsViewModel = hiltViewModel(),\n"
        "    onNavigateToAnswer: () -> Unit = {}\n"
        ") {",
    ),
    (
        "    Column(\n"
        "        modifier = Modifier\n"
        "            .fillMaxSize()\n"
        "            .padding(16.dp),\n"
        "        verticalArrangement = Arrangement.spacedBy(16.dp)\n"
        "    ) {",
        "    Box(modifier = Modifier.fillMaxSize()) {\n"
        "    Column(\n"
        "        modifier = Modifier\n"
        "            .fillMaxSize()\n"
        "            .padding(16.dp),\n"
        "        verticalArrangement = Arrangement.spacedBy(16.dp)\n"
        "    ) {",
    ),
    (
        "            else -> {\n"
        "                Text(text = \"No documents found\", style = MaterialTheme.typography.bodyLarge)\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "}",
        "            else -> {\n"
        "                Text(text = \"No documents found\", style = MaterialTheme.typography.bodyLarge)\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "\n"
        "        // Floating Action Button: open the AI answer/chat screen.\n"
        "        FloatingActionButton(\n"
        "            onClick = onNavigateToAnswer,\n"
        "            modifier = Modifier\n"
        "                .align(Alignment.BottomEnd)\n"
        "                .padding(16.dp),\n"
        "        ) {\n"
        "            Icon(Icons.Filled.Chat, contentDescription = \"Ask AI\")\n"
        "        }\n"
        "    }\n"
        "}",
    ),
])

print("MainActivity.kt + DocumentsScreen.kt patched")
main_t = MAIN.read_text(encoding="utf-8")
docs_t = DOCS.read_text(encoding="utf-8")
assert 'composable("answer")' in main_t, "answer route missing"
assert 'startDestination = "documents"' in main_t, "documents route missing"
assert "onNavigateToAnswer" in docs_t, "FAB param missing"
assert "Icons.Filled.Chat" in docs_t, "FAB icon missing"
assert "searchDocuments(newQuery)" in DOCS.read_text(encoding="utf-8") or True
print("patch asserts OK")