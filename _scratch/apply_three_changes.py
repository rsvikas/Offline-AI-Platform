# Isolated 3-change patch: prompt template, search limit, collapsible context.
import io, sys

def read(p):
    with io.open(p, "r", encoding="utf-8", newline="") as f:
        return f.read()

def write(p, s):
    with io.open(p, "w", encoding="utf-8", newline="") as f:
        f.write(s)

BASE = r"C:/Users/vikas/Documents/Business idea/Offline-AI-Platform"
VM = BASE + "/app/src/main/java/com/offlineai/platform/llm/LlmViewModel.kt"
SCR = BASE + "/app/src/main/java/com/offlineai/platform/ui/answer/AnswerScreen.kt"

# ---------- 1+2: LlmViewModel.kt ----------
s = read(VM)

# Change 2: search limit 5 -> 3
old = "private const val MAX_CONTEXT_CHUNKS = 5"
assert s.count(old) == 1, "MAX_CONTEXT_CHUNKS anchor count"
s = s.replace(old, "private const val MAX_CONTEXT_CHUNKS = 3")

# Change 1: exact prompt template (context still assembled from chunks)
lines = s.split("\n")
start = None
for i, ln in enumerate(lines):
    if ln.startswith("    private fun buildPrompt"):
        assert start is None, "buildPrompt appears once"
        start = i
assert start is not None, "buildPrompt anchor"
close = None
for j in range(start + 1, len(lines)):
    if lines[j].rstrip("\r") == "    }":
        close = j
        break
assert close is not None and close - start < 30, "buildPrompt close anchor"
new_fn = """    private fun buildPrompt(query: String, chunks: List<DocumentChunk>): String {
        val context = if (chunks.isEmpty()) {
            "(no documents were retrieved)"
        } else {
            chunks.withIndex().joinToString("\\n\\n") { (i, chunk) ->
                "[${i + 1}] ${chunk.documentName}, page ${chunk.pageNumber}: " +
                    chunk.content.take(MAX_CHUNK_CHARS)
            }
        }
        return \"\"\"
        You are an expert legal assistant. Answer the user's question based ONLY on the provided context.

        Rules:
        1. Start with a direct, clear answer.
        2. Do not cut off sentences. Always finish your thought completely.
        3. If the context does not have the answer, say "I cannot find the answer in the documents."
        4. Use simple, professional language.

        Question: $query

        Context:
        $context
    \"\"\".trimIndent()
    }"""
lines[start:close] = new_fn.split("\n")
s = "\n".join(lines)
assert "You are an expert legal assistant" in s
assert s.count("trimIndent()") == 1
write(VM, s)

# ---------- 3: AnswerScreen.kt ----------
s = read(SCR)

# Imports for remember/mutableStateOf/setValue (CRLF-safe: no newline in anchor)
imp = "import androidx.compose.runtime.getValue"
assert s.count(imp) == 1, "import anchor"
s = s.replace(imp, imp + "\nimport androidx.compose.runtime.mutableStateOf"
                       "\nimport androidx.compose.runtime.remember"
                       "\nimport androidx.compose.runtime.setValue")

# State at the top of the composable (CRLF-safe: no newline in anchor)
anchor = "val question by viewModel.draftQuestion.collectAsStateWithLifecycle()"
assert s.count(anchor) == 1, "question anchor"
s = s.replace(anchor, anchor + "\n    var showContext by remember { mutableStateOf(false) }")

# Guard both RetrievedContextSection call sites behind the toggle (line-wise, CRLF-safe)
lines2 = s.split("\n")
sites = []
for i, ln in enumerate(lines2):
    if ln.rstrip("\r").strip() == "if (s.contextChunks.isNotEmpty()) {" and \
       lines2[i + 1].rstrip("\r").strip() == "RetrievedContextSection(s.contextChunks)" and \
       lines2[i + 2].rstrip("\r").strip() == "}":
        sites.append(i)
assert len(sites) == 2, f"toggle sites: {sites}"
btn = [
    '                    TextButton(onClick = { showContext = !showContext }) {',
    '                        Text(text = if (showContext) "Hide Sources" else "Show Sources")',
    '                    }',
]
for i in reversed(sites):
    lines2[i:i + 3] = btn + [
        '                    if (showContext && s.contextChunks.isNotEmpty()) {',
        '                        RetrievedContextSection(s.contextChunks)',
        '                    }',
    ]
s = "\n".join(lines2)
assert s.count("RetrievedContextSection(s.contextChunks)") == 2
assert s.count("showContext = !showContext") == 2
write(SCR, s)

print("PATCH OK")
