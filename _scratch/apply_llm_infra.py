from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
MODEL_MANAGER = ROOT / "core/model-manager/src/main/java/com/offlineai/platform/core/modelmanager/ModelManager.kt"
OLD_VM = ROOT / "app/src/main/java/com/offlineai/platform/app/viewmodel/LlmViewModel.kt"
APP_GRADLE = ROOT / "app/build.gradle.kts"
MAIN_ACTIVITY = ROOT / "app/src/main/java/com/offlineai/platform/MainActivity.kt"
LLM_DIR = ROOT / "app/src/main/java/com/offlineai/platform/llm"

MODEL_MANAGER_NEW = ('''package com.offlineai.platform.core.modelmanager

import android.app.ActivityManager
import android.app.DownloadManager
import android.content.Context
import android.net.Uri
import android.util.Log
import java.io.File
import javax.inject.Inject

/**
 * Owns local LLM model selection and downloading.
 *
 *  - Reads device RAM via ActivityManager and picks a GGUF model:
 *      RAM >= 6 GB -> Llama-3.2-3B-Instruct-Q4_K_M.gguf   (~1.9 GB)
 *      RAM <  6 GB -> Phi-3-mini-4k-instruct-q4.gguf      (~2.2 GB)
 *  - Downloads with Android's DownloadManager (Wi-Fi only). DownloadManager
 *    cannot write to internal filesDir, so it stages the file in the app's
 *    PRIVATE external storage (Android/data/<pkg>/files/models/) and the
 *    finished file is copied into filesDir/models/ - the location required.
 *  - Survives process death: the download id + model name are persisted in
 *    SharedPreferences and progress resumes from DownloadManager.
 */
class ModelManager @Inject constructor(
    @ApplicationContext private val context: Context,
) {
    data class ModelSpec(val fileName: String, val url: String)

    sealed interface DownloadState {
        data object Ready : DownloadState
        data class Downloading(val percent: Int) : DownloadState
        data class Failed(val reason: String) : DownloadState
        data object Idle : DownloadState
    }

    companion object {
        private const val TAG = "ModelManager"
        private const val PREFS = "llm_model_prefs"
        private const val KEY_DOWNLOAD_ID = "download_id"
        private const val KEY_MODEL_FILE = "model_file"
        private const val MODEL_SUBDIR = "models"
        private const val MIN_RAM_FOR_3B = 6L * 1024 * 1024 * 1024 // 6 GB

        // Public GGUF mirrors on Hugging Face (file paths verified via HF API)
        private const val LLAMA_3_2_3B_URL =
            "https://huggingface.co/lmstudio-community/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf"
        private const val PHI_3_MINI_URL =
            "https://huggingface.co/microsoft/Phi-3-mini-4k-instruct-gguf/resolve/main/Phi-3-mini-4k-instruct-q4.gguf"
    }

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val downloadManager =
        context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager

    /** RAM tiering via ActivityManager. totalMem is the stable metric here. */
    fun selectModel(): ModelSpec {
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val info = ActivityManager.MemoryInfo()
        am.getMemoryInfo(info)
        val totalGb = info.totalMem / (1024.0 * 1024.0 * 1024.0)
        val availGb = info.availMem / (1024.0 * 1024.0 * 1024.0)
        val spec = if (info.totalMem >= MIN_RAM_FOR_3B) {
            ModelSpec("Llama-3.2-3B-Instruct-Q4_K_M.gguf", LLAMA_3_2_3B_URL)
        } else {
            ModelSpec("Phi-3-mini-4k-instruct-q4.gguf", PHI_3_MINI_URL)
        }
        Log.i(TAG, ("device RAM: total=%.1f GB, avail=%.1f GB -> selected " + spec.fileName)
            .format(totalGb, availGb))
        return spec
    }
'''
'''/** Final model location: filesDir/models/<fileName> (as required). */
    fun getFinalModelDir(): File = File(context.filesDir, MODEL_SUBDIR).apply { mkdirs() }

    /** DownloadManager staging dir: Android/data/<pkg>/files/models/ */
    private fun getStagingDir(): File =
        context.getExternalFilesDir(MODEL_SUBDIR) ?: getFinalModelDir()

    fun getModelFile(spec: ModelSpec): File = File(getFinalModelDir(), spec.fileName)

    /**
     * Called on every app launch. Returns the current state, enqueuing a
     * Wi-Fi-only DownloadManager download when the model is missing.
     */
    fun ensureDownloadEnqueued(): DownloadState {
        val savedName = prefs.getString(KEY_MODEL_FILE, null)
        if (savedName != null) {
            val final = File(getFinalModelDir(), savedName)
            if (final.exists() && final.length() > 0L) {
                Log.i(TAG, "model already present: ${final.absolutePath}")
                return DownloadState.Ready
            }
        }

        val spec = selectModel()
        prefs.edit().putString(KEY_MODEL_FILE, spec.fileName).apply()
        val finalFile = File(getFinalModelDir(), spec.fileName)
        if (finalFile.exists() && finalFile.length() > 0L) {
            Log.i(TAG, "model already present: ${finalFile.absolutePath}")
            return DownloadState.Ready
        }

        val savedId = prefs.getLong(KEY_DOWNLOAD_ID, -1L)
        if (savedId != -1L) {
            val state = queryDownloadState(savedId, spec)
            if (state !is DownloadState.Idle) return state
        }

        val request = DownloadManager.Request(Uri.parse(spec.url)).apply {
            setTitle(spec.fileName)
            setDescription("Offline LLM model")
            setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
            setAllowedOverMetered(false) // Wi-Fi only: the models are ~2 GB
            setAllowedOverRoaming(false)
            setDestinationInExternalFilesDir(context, MODEL_SUBDIR, spec.fileName)
        }
        val id = downloadManager.enqueue(request)
        prefs.edit().putLong(KEY_DOWNLOAD_ID, id).putString(KEY_MODEL_FILE, spec.fileName).apply()
        Log.i(TAG, "download enqueued (id=$id, Wi-Fi only): ${spec.url}")
        return DownloadState.Downloading(0)
    }

    /** Current progress for the persisted download (poll every ~1s from a VM). */
    fun queryDownloadState(): ModelDownloadState {
        val fileName = prefs.getString(KEY_MODEL_FILE, null) ?: return DownloadState.Idle
        val finalFile = File(getFinalModelDir(), fileName)
        if (finalFile.exists() && finalFile.length() > 0L) return DownloadState.Ready
        val id = prefs.getLong(KEY_DOWNLOAD_ID, -1L)
        if (id == -1L) return DownloadState.Idle
        return queryDownloadState(id, ModelSpec(fileName, ""))
    }

    private fun queryDownloadState(id: Long, spec: ModelSpec): ModelDownloadState {
        downloadManager.query(DownloadManager.Query().setFilterById(id)).use { cursor ->
            if (!cursor.moveToFirst()) return DownloadState.Idle // id unknown -> re-enqueue
            val status = cursor.getInt(
                cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_STATUS))
            val downloaded = cursor.getLong(
                cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_BYTES_DOWNLOADED_SO_FAR))
            val total = cursor.getLong(
                cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_TOTAL_SIZE_BYTES))
            val percent = if (total > 0) ((downloaded * 100) / total).toInt() else 0
            return when (status) {
                DownloadManager.STATUS_SUCCESSFUL -> {
                    // Move the finished file into filesDir/models/ as required
                    val staged = File(getStagingDir(), spec.fileName)
                    val final = File(getFinalModelDir(), spec.fileName)
                    if (!final.exists() && staged.exists() && staged.length() > 0L) {
                        staged.copyTo(final, overwrite = true)
                        Log.i(TAG, "copied model into filesDir/models (${final.length()} bytes)")
                    }
                    DownloadState.Ready
                }
                DownloadManager.STATUS_FAILED -> {
                    val reason = cursor.getInt(
                        cursor.getColumnIndexOrThrow(DownloadManager.COLUMN_REASON))
                    Log.w(TAG, "download failed (reason=$reason)")
                    DownloadState.Failed("DownloadManager status FAILED (reason=$reason)")
                }
                else -> DownloadState.Downloading(percent)
            }
        }
    }

    /** The ready .gguf file for the inference engine, or null while downloading. */
    fun getReadyModelFile(): File? {
        val fileName = prefs.getString(KEY_MODEL_FILE, null) ?: return null
        val file = File(getFinalModelDir(), fileName)
        return if (file.exists() && file.length() > 0L) file else null
    }
}
''')

# --- Write ModelManager.kt ---
MODEL_MANAGER.parent.mkdir(parents=True, exist_ok=True)
MODEL_MANAGER.write_bytes(MODEL_MANAGER_NEW.encode("utf-8"))
print("wrote ModelManager.kt (RAM tiering + DownloadManager)")

# --- Remove the superseded unused LlmViewModel (it injected the old mock engine) ---
if OLD_VM.exists():
    OLD_VM.unlink()
    print("deleted unused app/viewmodel/LlmViewModel.kt")

# --- app/build.gradle.kts: llama.cpp AAR dependency ---
g = APP_GRADLE.read_text(encoding="utf-8")
anchor = '''    // ONNX Runtime for on-device embeddings (all-MiniLM-L6-v2)
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.31.1")
'''
assert anchor in g, "gradle anchor not found"
g = g.replace(anchor, anchor + '''
    // llama.cpp prebuilt Android wrapper (GGUF inference, no CMake)
    implementation("com.llamatik:core:2.2.0")
''')
APP_GRADLE.write_bytes(g.encode("utf-8"))
print("patched app/build.gradle.kts (com.llamatik:core:2.2.0)")

# --- MainActivity: small download/inference status section above the search UI ---
m = MAIN_ACTIVITY.read_text(encoding="utf-8")
old_import = "import androidx.compose.foundation.layout.fillMaxSize\n"
assert m.count(old_import) == 1, "MainActivity import anchor not found"
m = m.replace(old_import, "import androidx.compose.foundation.layout.Column\nimport androidx.compose.foundation.layout.fillMaxSize\n")
old_imp2 = "import com.offlineai.platform.ui.documents.DocumentsScreen\n"
assert m.count(old_imp2) == 1, "MainActivity screen import anchor not found"
m = m.replace(old_imp2, "import com.offlineai.platform.llm.LlmModelStatusBar\nimport com.offlineai.platform.ui.documents.DocumentsScreen\n")
old_body = '''                ) {
                    DocumentsScreen()
                }'''
assert m.count(old_body) == 1, "MainActivity body anchor not found"
m = m.replace(old_body, '''                ) {
                    Column(modifier = Modifier.fillMaxSize()) {
                        // LLM model download/progress section (does not touch the search UI)
                        LlmModelStatusBar()
                        DocumentsScreen()
                    }
                }''')
MAIN_ACTIVITY.write_bytes(m.encode("utf-8"))
print("patched MainActivity.kt (LLM status section above DocumentsScreen)")

assert "selectModel(): ModelSpec" in MODEL_MANAGER.read_text(encoding="utf-8")
assert "ensureDownloadEnqueued" in MODEL_MANAGER.read_text(encoding="utf-8")
assert "com.llamatik:core:2.2.0" in APP_GRADLE.read_text(encoding="utf-8")
assert "LlmModelStatusBar()" in MAIN_ACTIVITY.read_text(encoding="utf-8")
assert not OLD_VM.exists()
print("ALL EDITS OK")