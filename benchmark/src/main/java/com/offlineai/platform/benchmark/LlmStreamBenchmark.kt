package com.offlineai.platform.benchmark

import androidx.benchmark.macro.BaselineProfileMode
import androidx.benchmark.macro.CompilationMode
import androidx.benchmark.macro.FrameTimingMetric
import androidx.benchmark.macro.Metric
import androidx.benchmark.macro.TraceSectionMetric
import androidx.benchmark.macro.junit4.MacrobenchmarkRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.uiautomator.By
import androidx.test.uiautomator.UiDevice
import androidx.test.uiautomator.Until
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Macrobenchmark for LLM streaming performance
 */
@RunWith(AndroidJUnit4::class)
class LlmStreamBenchmark {

    @get:Rule
    val benchmarkRule = MacrobenchmarkRule()

    @Test
    fun llmStreamingPerformance() = benchmarkRule.measureRepeated(
        packageName = "com.offlineai.platform",
        metrics = listOf(
            FrameTimingMetric(),
            TraceSectionMetric("Answer Generation")
        ),
        compilationMode = CompilationMode.PURE_HOT,
        iterations = 3,
        startupMode = androidx.benchmark.macro.StartupMode.COLD,
        baselineProfileMode = BaselineProfileMode.DISABLED
    ) {
        // Start the app
        val device = UiDevice.getInstance(instrumentation)
        startActivityAndWait()
        
        // Wait for the app to load and find the search input
        device.wait(Until.findObject(By.res("com.offlineai.platform:id/search_input")), 5000)
        
        // Input a search query
        val searchInput = device.findObject(By.res("com.offlineai.platform:id/search_input"))
        if (searchInput != null) {
            searchInput.text = "What are the penalties for non-compliance?"
        }
        
        // Find and click the generate button
        val generateButton = device.findObject(By.res("com.offlineai.platform:id/generate_button"))
        if (generateButton != null) {
            generateButton.click()
        }
        
        // Wait for token streaming to start
        device.wait(Until.findObject(By.text("Generating answer...")), 10000)
        
        // Wait for completion and capture performance during streaming
        device.wait(Until.findObject(By.textContains("Generated answer")), 30000)
    }
}