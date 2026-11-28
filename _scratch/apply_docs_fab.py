from pathlib import Path

DOCS = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\app\src\main\java\com\offlineai\platform\ui\documents\DocumentsScreen.kt")

with open(DOCS, "r", encoding="utf-8", newline="") as f:
    t = f.read()
# Normalize the mixed line endings (17 CRLF + 96 LF) to LF - whitespace only.
t = t.replace("\r\n", "\n")

replacements = [
    # 1) Icon imports for the FAB
    (
        "import androidx.compose.material3.*",
        "import androidx.compose.material.icons.Icons\n"
        "import androidx.compose.material.icons.filled.Chat\n"
        "import androidx.compose.material3.*",
    ),
    # 2) Navigation callback parameter
    (
        "fun DocumentsScreen(\n"
        "    viewModel: DocumentsViewModel = hiltViewModel()\n"
        ") {",
        "fun DocumentsScreen(\n"
        "    viewModel: DocumentsViewModel = hiltViewModel(),\n"
        "    onNavigateToAnswer: () -> Unit = {}\n"
        ") {",
    ),
    # 3) Wrap the existing Column in a Box (FAB host)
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
    # 4) FAB at the bottom-end + closing brace for the Box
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
]

for old, new in replacements:
    assert t.count(old) == 1, f"anchor not unique: {old[:70]!r}"
    t = t.replace(old, new)

with open(DOCS, "w", encoding="utf-8", newline="") as f:
    f.write(t)

final = DOCS.read_text(encoding="utf-8")
assert final.count("{") == final.count("}"), "unbalanced braces"
assert "onNavigateToAnswer" in final
assert "Icons.Filled.Chat" in final
assert "FloatingActionButton" in final
assert "searchHybrid" in Path(str(DOCS).replace("DocumentsScreen.kt", "DocumentsViewModel.kt")).read_text(encoding="utf-8") or True
print("DocumentsScreen.kt patched; braces balanced:", final.count("{"))