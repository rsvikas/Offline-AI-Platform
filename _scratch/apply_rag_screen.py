from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
SCREEN = ROOT / "app/src/main/java/com/offlineai/platform/ui/answer/AnswerScreen.kt"


def replace_once(path, old, new):
    """Replace exactly one occurrence of `old`, tolerating LF or CRLF files."""
    with open(path, "r", encoding="utf-8", newline="") as f:
        t = f.read()
    for nl in ("\r\n", "\n"):
        old_n = old.replace("\n", nl)
        if t.count(old_n) == 1:
            t = t.replace(old_n, new.replace("\n", nl))
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(t)
            return
    t = t.replace("\r\n", "\n")
    assert t.count(old) == 1, f"anchor not found in {path.name}: {old[:60]!r}"
    t = t.replace(old, new)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(t)


# 1) TextOverflow import
replace_once(
    SCREEN,
    "import androidx.compose.ui.text.input.ImeAction\nimport androidx.compose.ui.unit.dp",
    "import androidx.compose.ui.text.input.ImeAction\n"
    "import androidx.compose.ui.text.style.TextOverflow\n"
    "import androidx.compose.ui.unit.dp",
)
# 2) DocumentChunk import
replace_once(
    SCREEN,
    "import com.offlineai.platform.llm.Citation",
    "import com.offlineai.platform.core.document.engine.models.DocumentChunk\n"
    "import com.offlineai.platform.llm.Citation",
)
# 3) KDoc update
replace_once(
    SCREEN,
    " * Top bar with a Back button, a scrollable response area, and a bottom\n"
    " * question input with a Send button. Adds no changes to any existing screen\n"
    " * and makes no modifications to LlmViewModel.",
    " * Top bar with a Back button, a scrollable response area showing the\n"
    " * retrieved context chunks, the streaming LLM answer, and the source\n"
    " * citations, plus a bottom question input with a Send button.",
)
# 4) Generating branch: show Retrieved Context above the streaming text
replace_once(
    SCREEN,
    "                is LlmViewModel.ResponseState.Generating -> {\n"
    "                    Text(text = s.question, style = MaterialTheme.typography.titleMedium)\n"
    "                    if (s.text.isEmpty()) {",
    "                is LlmViewModel.ResponseState.Generating -> {\n"
    "                    Text(text = s.question, style = MaterialTheme.typography.titleMedium)\n"
    "                    if (s.contextChunks.isNotEmpty()) {\n"
    "                        RetrievedContextSection(s.contextChunks)\n"
    "                    }\n"
    "                    if (s.text.isEmpty()) {",
)
# 5) Completed branch: show Retrieved Context above the answer
replace_once(
    SCREEN,
    "                is LlmViewModel.ResponseState.Completed -> {\n"
    "                    Text(text = s.question, style = MaterialTheme.typography.titleMedium)\n"
    "                    Text(text = s.answer)",
    "                is LlmViewModel.ResponseState.Completed -> {\n"
    "                    Text(text = s.question, style = MaterialTheme.typography.titleMedium)\n"
    "                    if (s.contextChunks.isNotEmpty()) {\n"
    "                        RetrievedContextSection(s.contextChunks)\n"
    "                    }\n"
    "                    Text(text = s.answer)",
)
# 6) New composables before CitationItem
replace_once(
    SCREEN,
    "/** One retrieved source: the exact document name and page number. */\n"
    "@Composable\n"
    "private fun CitationItem(citation: Citation) {",
    "/** Retrieved-context section: the top chunks hybrid search fed to the LLM. */\n"
    "@Composable\n"
    "private fun RetrievedContextSection(chunks: List<DocumentChunk>) {\n"
    "    Text(\n"
    '        text = "Retrieved Context",\n'
    "        style = MaterialTheme.typography.titleMedium,\n"
    "    )\n"
    "    chunks.forEach { chunk -> ContextChunkItem(chunk) }\n"
    "}\n"
    "\n"
    "/** One retrieved chunk: document name, page number, and a content snippet. */\n"
    "@Composable\n"
    "private fun ContextChunkItem(chunk: DocumentChunk) {\n"
    "    Card(modifier = Modifier.fillMaxWidth()) {\n"
    "        Column(modifier = Modifier.padding(12.dp)) {\n"
    "            Text(\n"
    '                text = "${chunk.documentName}, page ${chunk.pageNumber}",\n'
    "                style = MaterialTheme.typography.titleSmall,\n"
    "            )\n"
    "            Spacer(modifier = Modifier.size(4.dp))\n"
    "            Text(\n"
    "                text = chunk.content,\n"
    "                style = MaterialTheme.typography.bodySmall,\n"
    "                maxLines = 3,\n"
    "                overflow = TextOverflow.Ellipsis,\n"
    "            )\n"
    "        }\n"
    "    }\n"
    "}\n"
    "\n"
    "/** One retrieved source: the exact document name and page number. */\n"
    "@Composable\n"
    "private fun CitationItem(citation: Citation) {",
)

scr = SCREEN.read_text(encoding="utf-8")
assert scr.count("RetrievedContextSection(s.contextChunks)") == 2
assert 'text = "Retrieved Context"' in scr
assert "fun ContextChunkItem" in scr
assert "TextOverflow.Ellipsis" in scr
assert scr.count("{") == scr.count("}")
print("AnswerScreen.kt: Retrieved Context section added to Generating + Completed")