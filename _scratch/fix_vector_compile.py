from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
EMBEDDER = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/embedding/OnDeviceEmbedder.kt"
TOKENIZER = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/embedding/WordPieceTokenizer.kt"

# 1) OrtSession.Result.get(String) returns java.util.Optional<OnnxValue>, which has
#    no .value member. Result also exposes get(int index) -> OnnxValue directly.
#    We always read the first (and only) output, so use the index accessor.
emb = EMBEDDER.read_text(encoding="utf-8")
old = 'val value = result[outputName]?.value ?: return null'
assert emb.count(old) == 1, "embedder accessor line not found"
emb = emb.replace(old, 'val value = result.get(0).value ?: return null')
EMBEDDER.write_bytes(emb.encode("utf-8"))
print("fixed OnDeviceEmbedder.kt (Result.get(0) accessor)")

# 2) The apply script collapsed double backslashes; restore valid Kotlin escapes.
tok = TOKENIZER.read_text(encoding="utf-8")
pairs = [
    (r'Regex("\s+")', r'Regex("\\s+")'),
    (r'Regex("\p{Mn}")', r'Regex("\\p{Mn}")'),
]
for old, new in pairs:
    assert tok.count(old) == 1, f"pattern not found exactly once: {old}"
    tok = tok.replace(old, new)
TOKENIZER.write_bytes(tok.encode("utf-8"))
print("fixed WordPieceTokenizer.kt (regex escapes)")