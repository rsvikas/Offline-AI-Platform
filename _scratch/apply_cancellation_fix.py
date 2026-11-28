from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
DOCS_VM = ROOT / "app/src/main/java/com/offlineai/platform/ui/documents/DocumentsViewModel.kt"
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
    # Mixed line endings inside the anchor span: normalize file to LF, retry.
    t = t.replace("\r\n", "\n")
    assert t.count(old) == 1, f"anchor not found in {path.name}: {old[:60]!r}"
    t = t.replace(old, new)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(t)


# --- 1) DocumentsViewModel: do not convert cancellation into an Error state ---
replace_once(
    DOCS_VM,
    "import kotlinx.coroutines.Job",
    "import kotlinx.coroutines.CancellationException\nimport kotlinx.coroutines.Job",
)
replace_once(
    DOCS_VM,
    "            } catch (e: Exception) {\n"
    '                _uiState.value = DocumentsUiState.Error(e.message ?: "Search failed")\n'
    "            }",
    "            } catch (e: CancellationException) {\n"
    "                // Rapid typing cancels the previous search job. That is normal\n"
    "                // coroutine cancellation, not a search failure - rethrow so the\n"
    '                // job completes silently and no "StandaloneCoroutine was\n'
    "                // cancelled\" Error state (and therefore no toast) is produced.\n"
    "                throw e\n"
    "            } catch (e: Exception) {\n"
    '                _uiState.value = DocumentsUiState.Error(e.message ?: "Search failed")\n'
    "            }",
)

# --- 2) LlmViewModel: same lifecycle hygiene for the answer pipeline ---
replace_once(
    LLM_VM,
    "import kotlinx.coroutines.Dispatchers",
    "import kotlinx.coroutines.CancellationException\nimport kotlinx.coroutines.Dispatchers",
)
replace_once(
    LLM_VM,
    "    } catch (t: Throwable) {\n"
    "        // Retrieval failure must not crash generation - answer without context.\n"
    '        Log.w(TAG, "context retrieval failed, answering without context: ${t.message}")\n'
    "        emptyList()\n"
    "    }",
    "    } catch (c: CancellationException) {\n"
    "        // The send coroutine was cancelled while retrieving context (e.g.,\n"
    "        // ViewModel cleared). Rethrow - this is not a retrieval failure.\n"
    "        throw c\n"
    "    } catch (t: Throwable) {\n"
    "        // Retrieval failure must not crash generation - answer without context.\n"
    '        Log.w(TAG, "context retrieval failed, answering without context: ${t.message}")\n'
    "        emptyList()\n"
    "    }",
)
replace_once(
    LLM_VM,
    "            } catch (t: Throwable) {\n"
    '                Log.e(TAG, "generation failed: ${t.javaClass.simpleName}: ${t.message}")\n'
    '                _responseState.value = ResponseState.Error(t.message ?: "Generation failed")\n'
    "            }",
    "            } catch (c: CancellationException) {\n"
    "                // Coroutine cancelled mid-generation (e.g., ViewModel cleared).\n"
    "                // Rethrow so cancellation completes silently - no Error state.\n"
    "                throw c\n"
    "            } catch (t: Throwable) {\n"
    '                Log.e(TAG, "generation failed: ${t.javaClass.simpleName}: ${t.message}")\n'
    '                _responseState.value = ResponseState.Error(t.message ?: "Generation failed")\n'
    "            }",
)

# --- sanity checks ---
docs = DOCS_VM.read_text(encoding="utf-8")
llm = LLM_VM.read_text(encoding="utf-8")
assert "import kotlinx.coroutines.CancellationException" in docs
assert docs.count("catch (e: CancellationException)") == 1
assert docs.count("throw e") == 1
assert docs.count("{") == docs.count("}")
assert "import kotlinx.coroutines.CancellationException" in llm
assert llm.count("catch (c: CancellationException)") == 2
assert llm.count("throw c") == 2
assert llm.count("{") == llm.count("}")
print("cancellation fixes applied to DocumentsViewModel.kt and LlmViewModel.kt")