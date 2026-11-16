package com.offlineai.platform.ui.documents

import androidx.test.espresso.Espresso.onView
import androidx.test.espresso.action.ViewActions.click
import androidx.test.espresso.action.ViewActions.typeText
import androidx.test.espresso.assertion.ViewAssertions.matches
import androidx.test.espresso.matcher.ViewMatchers.*
import androidx.test.ext.junit.rules.ActivityScenarioRule
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.offlineai.platform.R
import com.offlineai.platform.ui.main.MainActivity
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith

/**
 * Instrumented UI tests for Answer Generation functionality
 */
@RunWith(AndroidJUnit4::class)
class AnswerGenerationUiTest {

    @get:Rule
    val activityRule = ActivityScenarioRule(MainActivity::class.java)

    @Test
    fun testSearchInputAndSubmission() {
        // Test that search input works
        onView(withId(R.id.search_input))
            .perform(typeText("What are the penalties?"))
            .check(matches(withText("What are the penalties?")))

        // Test that generate button is present and clickable
        onView(withId(R.id.generate_button))
            .check(matches(isDisplayed()))
            .perform(click())
    }

    @Test
    fun testAnswerGenerationState() {
        // Test that answer generation shows the right UI states
        onView(withId(R.id.answer_query_input))
            .perform(typeText("What are the penalties for non-compliance?"))
        
        onView(withId(R.id.generate_answer_button))
            .perform(click())
        
        // Should show generating state
        onView(withText("Generating answer..."))
            .check(matches(isDisplayed()))
    }

    @Test
    fun testCitationCardsDisplay() {
        // Test that citation cards are displayed with proper format
        onView(withId(R.id.answer_query_input))
            .perform(typeText("What are the penalties?"))
        
        onView(withId(R.id.generate_answer_button))
            .perform(click())
        
        // Check that citation cards are visible
        onView(withText("Sources:"))
            .check(matches(isDisplayed()))
    }

    @Test
    fun testCitationFormat() {
        // Test that citations show in correct format [Document Name, Page X]
        onView(withId(R.id.answer_query_input))
            .perform(typeText("What are the penalties?"))
        
        onView(withId(R.id.generate_answer_button))
            .perform(click())
        
        // Verify citation format appears
        onView(withText(containsString("[Document Name, Page")))
            .check(matches(isDisplayed()))
    }
}