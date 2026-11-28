from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
LLM_VM = ROOT / "app/src/main/java/com/offlineai/platform/llm/LlmViewModel.kt"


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


# 1) Generating now carries the retrieved context chunks
replace_once(
    LLM_VM,
    "        /** Streaming tokens; [text] is the partial answer generated so far. */\n"
    "        data class Generating(val question: String, val text: String) : ResponseState",
    "        /** Streaming tokens; [text] is the partial answer generated so far.\n"
    "         *  [contextChunks] holds what hybrid search fed to the model. */\n"
    "        data class Generating(\n"
    "            val question: String,\n"
    "            val text: String,\n"
    "            val contextChunks: List<DocumentChunk> = emptyList(),\n"
    "        ) : ResponseState",
)
# 2) Completed now carries citations AND the retrieved context chunks
replace_once(
    LLM_VM,
    "        /** Generation finished with the full answer and its source citations. */\n"
    "        data class Completed(\n"
    "            val question: String,\n"
    "            val answer: String,\n"
    "            val citations: List<Citation>,\n"
    "        ) : ResponseState",
    "        /** Generation finished with the full answer, its source citations, and\n"
    "         *  the retrieved context chunks that grounded the answer. */\n"
    "        data class Completed(\n"
    "            val question: String,\n"
    "            val answer: String,\n"
    "            val citations: List<Citation>,\n"
    "            val contextChunks: List<DocumentChunk> = emptyList(),\n"
    "        ) : ResponseState",
)
# 3) After retrieval succeeds, publish the context so the UI can show it
#    immediately (before the first token arrives).
replace_once(
    LLM_VM,
    "                val chunks = retrieveContext(q)\n"
    "                val prompt = buildPrompt(q, chunks)\n"
    "                val citations = chunks.map { Citation(it.documentName, it.pageNumber) }\n"
    "                val answer = StringBuilder()",
    "                val chunks = retrieveContext(q)\n"
    "                val prompt = buildPrompt(q, chunks)\n"
    "                val citations = chunks.map { Citation(it.documentName, it.pageNumber) }\n"
    "                // Publish the retrieved context right away so the UI can show\n"
    "                // it while the answer streams.\n"
    '                _responseState.value = ResponseState.Generating(q, "", chunks)\n'
    "                val answer = StringBuilder()",
)
# 4) Token stream + Completed include the context chunks
replace_once(
    LLM_VM,
    "                llmEngine.generate(prompt) { piece ->\n"
    "                    answer.append(piece)\n"
    "                    _responseState.value = ResponseState.Generating(q, answer.toString())\n"
    "                }\n"
    "                _responseState.value = ResponseState.Completed(q, answer.toString(), citations)",
    "                llmEngine.generate(prompt) { piece ->\n"
    "                    answer.append(piece)\n"
    "                    _responseState.value =\n"
    "                        ResponseState.Generating(q, answer.toString(), chunks)\n"
    "                }\n"
    "                _responseState.value =\n"
    "                    ResponseState.Completed(q, answer.toString(), citations, chunks)",
)

vm = LLM_VM.read_text(encoding="utf-8")
assert vm.count("contextChunks: List<DocumentChunk>") == 2
assert vm.count('Generating(q, "", chunks)') == 1
assert vm.count("Generating(q, answer.toString(), chunks)") == 1
assert vm.count("Completed(q, answer.toString(), citations, chunks)") == 1
assert vm.count("{") == vm.count("}")
print("LlmViewModel.kt: contextChunks wired into Generating + Completed")