package com.offlineai.platform.llm

import android.util.Log
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.offlineai.platform.core.modelmanager.ModelManager
import dagger.hilt.android.lifecycle.HiltViewModel
import javax.inject.Inject
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Kicks off the local LLM model download on first launch, reports progress,
 * and runs a basic logged inference test as soon as the .gguf is on the device.
 */
@HiltViewModel
class ModelDownloadViewModel @Inject constructor(
    private val modelManager: ModelManager,
    private val llmEngine: LlmEngine,
) : ViewModel() {

    sealed interface UiState {
        data object NotDownloaded : UiState
        data class Downloading(val percent: Int) : UiState
        data object Ready : UiState
        data class Failed(val message: String) : UiState
    }

    companion object { private const val TAG = "ModelDownload" }

    private val _uiState = MutableStateFlow<UiState>(UiState.NotDownloaded)
    val uiState: StateFlow<UiState> = _uiState.asStateFlow()

    private var inferenceTested = false

    init {
        viewModelScope.launch(Dispatchers.IO) {
            var state = modelManager.ensureDownloadEnqueued()
            _uiState.value = map(state)
            // Poll DownloadManager while the ~2 GB model is downloading.
            while (isActive && state is ModelManager.DownloadState.Downloading) {
                delay(1_000)
                state = modelManager.queryDownloadState()
                _uiState.value = map(state)
            }
            // The app does NOT crash while the model is downloading - inference
            // only starts once the .gguf is fully on the device.
            if (state is ModelManager.DownloadState.Ready && !inferenceTested) {
                inferenceTested = true
                Log.i(TAG, "model ready - running basic inference test")
                llmEngine.generate("Hello", callback = { piece ->
                    Log.i(TAG, "llm output: $piece")
                })
            }
        }
    }

    private fun map(state: ModelManager.DownloadState): UiState = when (state) {
        is ModelManager.DownloadState.Ready -> UiState.Ready
        is ModelManager.DownloadState.Downloading -> UiState.Downloading(state.percent)
        is ModelManager.DownloadState.Failed -> UiState.Failed(state.reason)
        ModelManager.DownloadState.Idle -> UiState.NotDownloaded
    }
}