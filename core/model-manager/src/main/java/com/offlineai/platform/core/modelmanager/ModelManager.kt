package com.offlineai.platform.core.modelmanager

import android.app.ActivityManager
import android.app.DownloadManager
import android.content.ComponentCallbacks2
import android.content.Context
import android.content.res.Configuration
import dagger.hilt.android.qualifiers.ApplicationContext
import android.net.Uri
import android.util.Log
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import javax.inject.Inject

/**
 * Owns local LLM model selection, downloading and the native-model lifetime hint.
 *
 *  - Resolves the active [LlamaPreset] from device RAM via [LlamaPresets]: five
 *    tiers (4/6/8/12/16 GB) with a verified default model, curated alternatives
 *    and the context/thread/token budget for that tier. Devices below 4 GB total
 *    RAM get no preset and stay on the retrieval-only Search & Cite path.
 *  - Downloads with Android's DownloadManager (Wi-Fi only). DownloadManager
 *    cannot write to internal filesDir, so it stages the file in the app's
 *    PRIVATE external storage (Android/data/<pkg>/files/models/) and the
 *    finished file is copied into filesDir/models/ - the location required.
 *  - Survives process death: the download id + model name are persisted in
 *    SharedPreferences and progress resumes from DownloadManager.
 *  - Forwards system memory-trim callbacks to the inference engine, the only
 *    component that can release the native model (`LlamaBridge.shutdown()`).
 */
class ModelManager @Inject constructor(
    @ApplicationContext private val context: Context,
) : ComponentCallbacks2 {
    data class ModelSpec(val fileName: String, val url: String)

    sealed interface DownloadState {
        data object Ready : DownloadState
        data class Downloading(val percent: Int) : DownloadState
        data class Failed(val reason: String) : DownloadState
        data object Idle : DownloadState
    }

    /** Memory-trim forwarder; the inference engine registers the unload callback. */
    fun interface OnMemoryTrim {
        fun onTrimMemory(level: Int)
    }

    companion object {
        private const val TAG = "ModelManager"
        private const val DIAG = "DiagLog"
        private const val PREFS = "llm_model_prefs"
        private const val KEY_DOWNLOAD_ID = "download_id"
        private const val KEY_MODEL_FILE = "model_file"
        private const val MODEL_SUBDIR = "models"

        /**
         * One registration and one listener per process. Hilt may hand out several
         * ModelManager instances (the class is not @Singleton), so this state cannot
         * live on the instance without registering duplicate callbacks.
         */
        private val trimCallbackRegistered = AtomicBoolean(false)

        @Volatile
        private var trimListener: OnMemoryTrim? = null
    }

    init {
        // The application context outlives every ModelManager instance, so the
        // callback is never unregistered; only the first instance registers it.
        if (trimCallbackRegistered.compareAndSet(false, true)) {
            context.applicationContext.registerComponentCallbacks(this)
        }
    }

    /**
     * Registers the component that owns the native model. Called by the inference
     * engine; a later registration replaces the earlier one.
     */
    fun setMemoryTrimListener(listener: OnMemoryTrim?) {
        trimListener = listener
    }

    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val downloadManager =
        context.getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager

    /** Current device memory snapshot (total RAM is the stable tiering metric). */
    private fun readMemory(): ActivityManager.MemoryInfo {
        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val info = ActivityManager.MemoryInfo()
        am.getMemoryInfo(info)
        return info
    }

    /**
     * The active preset for this device, resolved from total/available RAM, or null
     * when the device cannot run an LLM at all (< 4 GB total -> Search & Cite only).
     */
    fun selectPreset(): LlamaPreset? {
        val info = readMemory()
        val preset = LlamaPresets.forTotalRam(info.totalMem, info.availMem)
        Log.i(
            TAG,
            "device RAM: total=%.1f GB, avail=%.1f GB -> tier=%s".format(
                info.totalMem / (1024.0 * 1024.0 * 1024.0),
                info.availMem / (1024.0 * 1024.0 * 1024.0),
                preset?.tier ?: "none (retrieval only)"
            )
        )
        if (preset == null) {
            Log.d(DIAG, "preset none - total RAM below 4 GB, retrieval-only Search & Cite")
        } else {
            val runtime = preset.runtime
            val sampler = preset.defaultModel.sampler
            Log.d(
                DIAG,
                "preset tier=${preset.tier} model=${preset.defaultModel.fileName} quant=${preset.defaultModel.quantization} sizeMb=${preset.defaultModel.approxSizeMb}"
            )
            Log.d(
                DIAG,
                "preset runtime contextLength=${runtime.contextLength} batchSize=${runtime.batchSize} numThreads=${runtime.numThreads} maxTokens=${runtime.maxTokens} useMmap=${runtime.useMmap} flashAttention=${runtime.flashAttention} gpuLayers=${runtime.gpuLayers}"
            )
            Log.d(
                DIAG,
                "preset sampler temperature=${sampler.temperature} topP=${sampler.topP} topK=${sampler.topK} repeatPenalty=${sampler.repeatPenalty}"
            )
        }
        return preset
    }

    /** True when this device has enough RAM to download and run an LLM. */
    fun isLlmSupported(): Boolean = selectPreset() != null

    /**
     * The default model of the active tier, as a download spec.
     *
     * Falls back to the smallest tier's model when the device is under 4 GB: such
     * devices never download ([ensureDownloadEnqueued] returns Idle), so the value
     * is only logged and never fetched.
     */
    fun selectModel(): ModelSpec {
        val preset = selectPreset() ?: LlamaPresets.TIER_4GB
        val model = preset.defaultModel
        Log.i(
            TAG,
            "tier=${preset.tier} -> model ${model.fileName} " +
                "(${model.quantization}, ~${model.approxSizeMb} MB)"
        )
        return ModelSpec(model.fileName, model.url)
    }
/** Final model location: filesDir/models/<fileName> (as required). */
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

        // Under 4 GB total RAM: never download a model - stay retrieval-only.
        if (selectPreset() == null) {
            Log.w(
                TAG,
                "device RAM below ${LlamaPresets.MIN_RAM_FOR_LLM_BYTES / (1024 * 1024 * 1024)} GB " +
                    "- staying on retrieval-only Search & Cite"
            )
            return DownloadState.Idle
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
    fun queryDownloadState(): DownloadState {
        val fileName = prefs.getString(KEY_MODEL_FILE, null) ?: return DownloadState.Idle
        val finalFile = File(getFinalModelDir(), fileName)
        if (finalFile.exists() && finalFile.length() > 0L) return DownloadState.Ready
        val id = prefs.getLong(KEY_DOWNLOAD_ID, -1L)
        if (id == -1L) return DownloadState.Idle
        return queryDownloadState(id, ModelSpec(fileName, ""))
    }

    private fun queryDownloadState(id: Long, spec: ModelSpec): DownloadState {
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

    // ------------- ComponentCallbacks2: memory-trim forwarding -------------

    /**
     * Forwards every trim level verbatim. The engine decides which levels mean
     * "release the model" (background / critical) because it owns the native handle.
     */
    override fun onTrimMemory(level: Int) {
        trimListener?.onTrimMemory(level)
    }

    /** Last-resort signal - the process is about to be killed: free the model now. */
    override fun onLowMemory() {
        trimListener?.onTrimMemory(ComponentCallbacks2.TRIM_MEMORY_COMPLETE)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        // No-op: a configuration change never affects the loaded model.
    }
}
