from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
APP_GRADLE = ROOT / "app/build.gradle.kts"
EMBEDDER = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/embedding/OnDeviceEmbedder.kt"
REPO = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/DocumentRepository.kt"
HYBRID = ROOT / "core/database/src/main/java/com/offlineai/platform/core/database/HybridSearchEngine.kt"

# 1) ABI filter — strips the three ORT ABIs the Pixel 9 will never load
g = APP_GRADLE.read_text(encoding="utf-8")
old = '        versionName = "1.0"\n'
assert g.count(old) == 1, "versionName anchor not found"
g = g.replace(old, '''        versionName = "1.0"

        ndk {
            // The debug APK carried ORT native libs for 4 ABIs (~130 MB of the APK).
            // The Pixel 9 test device is arm64-v8a; strip the other three.
            abiFilters += listOf("arm64-v8a")
        }
''')
APP_GRADLE.write_bytes(g.encode("utf-8"))
print("patched app/build.gradle.kts (abiFilters arm64-v8a)")

# 2) embedder asset names must match what download_model.py produces
e = EMBEDDER.read_text(encoding="utf-8")
pairs = [
    ('private const val MODEL_ASSET = "models/all-MiniLM-L6-v2.onnx"',
     'private const val MODEL_ASSET = "models/model.onnx"'),
    ('private const val VOCAB_ASSET = "models/all-MiniLM-L6-v2-vocab.txt"',
     'private const val VOCAB_ASSET = "models/vocab.txt"'),
    (''' * Required asset files (drop into app/src/main/assets/models/):
 *   - all-MiniLM-L6-v2.onnx       ONNX export of the sentence transformer
 *   - all-MiniLM-L6-v2-vocab.txt  BERT WordPiece vocabulary, one token per line''',
     ''' * Required asset files (produced by download_model.py):
 *   - models/model.onnx   fp32 ONNX export of all-MiniLM-L6-v2 (~86 MB)
 *   - models/vocab.txt    BERT WordPiece vocabulary (~30k tokens)'''),
]
for old, new in pairs:
    assert e.count(old) == 1, f"embedder anchor not found: {old[:60]}"
    e = e.replace(old, new)
EMBEDDER.write_bytes(e.encode("utf-8"))
print("patched OnDeviceEmbedder.kt (asset names model.onnx / vocab.txt)")

# 3) per-query + skip logging on the embedder
old_ret = '        return try {'
assert e.count(old_ret) == 1, "embed return try not found"
e = e.replace(old_ret, '        val vector = try {')
old_catch = '''        } catch (t: Throwable) {
            Log.w(TAG, "embedding failed: ${t.javaClass.simpleName}: ${t.message}")
            null
        }
'''
assert e.count(old_catch) == 1, "embed catch not found"
e = e.replace(old_catch, '''        } catch (t: Throwable) {
            Log.w(TAG, "embedding failed: ${t.javaClass.simpleName}: ${t.message}")
            null
        }
        if (vector != null) {
            Log.i(TAG, "embedded ${encoding.inputIds.size} tokens -> ${vector.size}-dim vector")
        }
        return vector
''')
EMBEDDER.write_bytes(e.encode("utf-8"))
print("patched OnDeviceEmbedder.kt (per-query embed logging)")

# 4) searchSemantic + hybrid logging so the vector path is visible in logcat
r = REPO.read_text(encoding="utf-8")
old_imports = 'import androidx.sqlite.db.SimpleSQLiteQuery\n'
assert r.count(old_imports) == 1, "repo import anchor not found"
r = r.replace(old_imports, 'import android.util.Log\nimport androidx.sqlite.db.SimpleSQLiteQuery\n')
old_iface = '\ninterface DocumentRepository {'
assert r.count(old_iface) == 1, "repo interface anchor not found"
r = r.replace(old_iface, '\nprivate const val TAG = "HybridSearch"\n\ninterface DocumentRepository {')
old_sem = '''            val queryVector = embedder.embed(trimmed)
                ?: return@withContext emptyList() // model/vocab not bundled yet

            val rows = embeddingDao.getAll()'''
assert r.count(old_sem) == 1, "searchSemantic embed anchor not found"
r = r.replace(old_sem, '''            val queryVector = embedder.embed(trimmed)
            if (queryVector == null) {
                Log.i(TAG, "searchSemantic: model/vocab unavailable - skipping vector side")
                return@withContext emptyList()
            }

            val rows = embeddingDao.getAll()''')
old_top = '''            val topIds = scored.sortedByDescending { it.second }.take(limit).map { it.first }
            topIds.mapNotNull { id -> chunkDao.getChunkById(id)?.toDocumentChunk() }'''
assert r.count(old_top) == 1, "searchSemantic top anchor not found"
r = r.replace(old_top, '''            val topIds = scored.sortedByDescending { it.second }.take(limit).map { it.first }
            Log.i(TAG, "searchSemantic: ranked ${rows.size} vectors for '${trimmed.take(40)}'")
            val results = topIds.mapNotNull { id -> chunkDao.getChunkById(id)?.toDocumentChunk() }
            if (results.isNotEmpty()) {
                Log.d(TAG, "searchSemantic: top hit '${results[0].documentName}' p${results[0].pageNumber} score=${scored.maxOf { it.second }}")
            }
            results''')
REPO.write_bytes(r.encode("utf-8"))
print("patched DocumentRepository.kt (searchSemantic logging)")

# 5) HybridSearchEngine logging
h = HYBRID.read_text(encoding="utf-8")
old_fuse = '''            // Combine results using RRF
            return@withContext fuseResults(keywordList, semanticList, limit)'''
assert h.count(old_fuse) == 1, "hybrid fuse anchor not found"
h = h.replace(old_fuse, '''            // Combine results using RRF
            val fused = fuseResults(keywordList, semanticList, limit)
            Log.d(TAG, "hybrid: keyword=${keywordList.size} semantic=${semanticList.size} fused=${fused.size}")
            return@withContext fused''')
old_disp = 'import kotlinx.coroutines.Dispatchers\n'
assert h.count(old_disp) == 1, "hybrid import anchor not found"
h = h.replace(old_disp, 'import android.util.Log\nimport kotlinx.coroutines.Dispatchers\n')
old_cls = 'class HybridSearchEngine('
assert h.count(old_cls) == 1, "hybrid class anchor not found"
h = h.replace(old_cls, 'private const val TAG = "HybridSearch"\n\nclass HybridSearchEngine(')
HYBRID.write_bytes(h.encode("utf-8"))
print("patched HybridSearchEngine.kt (hybrid logging)")

assert 'abiFilters += listOf("arm64-v8a")' in APP_GRADLE.read_text(encoding="utf-8")
assert 'models/model.onnx' in EMBEDDER.read_text(encoding="utf-8")
assert 'models/vocab.txt' in EMBEDDER.read_text(encoding="utf-8")
assert 'embedded ${encoding.inputIds.size} tokens' in EMBEDDER.read_text(encoding="utf-8")
assert 'searchSemantic: ranked ${rows.size} vectors' in REPO.read_text(encoding="utf-8")
assert 'hybrid: keyword=${keywordList.size}' in HYBRID.read_text(encoding="utf-8")
print("ALL EDITS OK")