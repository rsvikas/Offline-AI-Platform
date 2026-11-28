from pathlib import Path

EMBEDDER = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\core/database/src/main/java/com/offlineai/platform/core/database/embedding/OnDeviceEmbedder.kt")

src = EMBEDDER.read_text(encoding="utf-8")
old = '''        val vector = try {
            val encoding = wordPieceTokenizer.encode(text)
'''
new = '''        val encoding = wordPieceTokenizer.encode(text)
        val vector = try {
'''
assert src.count(old) == 1, "embed try block not found"
src = src.replace(old, new)
EMBEDDER.write_bytes(src.encode("utf-8"))
print("fixed OnDeviceEmbedder.kt (encoding declared outside try)")