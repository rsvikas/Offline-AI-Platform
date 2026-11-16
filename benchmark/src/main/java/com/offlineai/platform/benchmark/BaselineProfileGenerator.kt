package com.offlineai.platform.benchmark

import androidx.benchmark.macro.BaselineProfileRule
import androidx.benchmark.macro.CompilationMode
import androidx.benchmark.macro.StartupMode
import androidx.benchmark.macro.StartupTimingMetric
import androidx.test.ext.junit.runners.AndroidJUnit4
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Baseline Profile Generator for optimizing app startup and LLM streaming performance
 */
@RunWith(AndroidJUnit4::class)
class BaselineProfileGenerator {

    @get:Rule
    val baselineProfileRule = BaselineProfileRule()

    @Test
    fun generate() {
        baselineProfileRule.collectBaselineProfile(
            packageName = "com.offlineai.platform",
            // Define the startup journey
            includeStartup = true,
            startupMode = StartupMode.COLD,
            startupMetrics = listOf(StartupTimingMetric()),
            // Define the search & streaming journey
            includeSearch = true,
            searchActions = {
                // Simulate a user search
                device.pressEnter()
            },
            // Include token streaming scenario  
            includeStreaming = true,
            streamingActions = {
                // Simulate clicking on a citation card
                device.findObject(
                    androidx.test.uiautomator.By.textContains("[Document Name, Page")
                )?.click()
            },
            // Configure compilation mode for profiling
            compilationMode = CompilationMode.PURE_HOT
        )
    }
}