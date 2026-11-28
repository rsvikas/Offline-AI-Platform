package com.offlineai.platform.llm

import android.content.Context
import android.util.Log
import org.json.JSONObject

/**
 * Immutable description of the content pack that ships with the app, read from
 * `assets/manifest.json`.
 *
 * The pack tells the app WHAT it is grounded in (display name, subject, backing
 * database and embedding model) and HOW the model should behave
 * ([rolePersona] / [domainRules]). Every field is optional: if the asset is
 * missing or malformed the loader falls back to [DEFAULT], so the app keeps
 * working with universal grounding and fallback rules.
 */
data class PackManifest(
    /** Stable identifier of the pack, e.g. "karnataka_legal_v1". */
    val packageId: String,
    /** Human-readable pack name shown in the UI. */
    val displayName: String,
    /** Broad subject area, e.g. "Law". */
    val primarySubject: String,
    /** Pack content version, e.g. "1.0.0". */
    val version: String,
    /** Path of the SQLite knowledge base inside the assets folder. */
    val databaseFile: String,
    /** Name of the embedding model used to build the vector index. */
    val embeddingModel: String,
    /** Dimensionality of the embedding vectors. */
    val embeddingDimensions: Int,
    /** System persona injected at the top of every prompt. */
    val rolePersona: String,
    /** Domain-specific answering rules injected into every prompt. */
    val domainRules: String,
    /** Optional starter questions offered by the UI. */
    val sampleQuestions: List<String>,
) {
    companion object {
        private const val TAG = "PackManifest"

        /** Asset path (relative to the `assets/` folder) of the pack manifest. */
        const val ASSET_FILE_NAME = "manifest.json"

        /** Generic persona used when the pack provides none. */
        private const val DEFAULT_ROLE_PERSONA =
            "You are a helpful assistant that answers questions using the user's documents."

        /** Domain-agnostic guidance used when the pack provides none. */
        private const val DEFAULT_DOMAIN_RULES =
            "Prefer the exact wording used in the context and do not replace specific " +
                "names or terms with vague, generic phrases."

        /**
         * Safe fallback used when `assets/manifest.json` is missing or malformed.
         * Keeps universal grounding and fallback behaviour working offline.
         */
        val DEFAULT = PackManifest(
            packageId = "default_pack",
            displayName = "Offline Knowledge Base",
            primarySubject = "General",
            version = "0.0.0",
            databaseFile = "databases/knowledge.db",
            embeddingModel = "all-MiniLM-L6-v2",
            embeddingDimensions = 384,
            rolePersona = DEFAULT_ROLE_PERSONA,
            domainRules = DEFAULT_DOMAIN_RULES,
            sampleQuestions = emptyList(),
        )

        /**
         * Reads `assets/manifest.json` and parses it, returning [DEFAULT] if the
         * asset is missing, unreadable or malformed. Never throws.
         */
        fun load(context: Context): PackManifest {
            val rawJson = try {
                context.assets.open(ASSET_FILE_NAME).bufferedReader().use { it.readText() }
            } catch (t: Throwable) {
                Log.w(TAG, "manifest.json not found in assets; using defaults: ${t.message}")
                return DEFAULT
            }
            return parse(rawJson)
        }

        /** Parses [rawJson], falling back to [DEFAULT] for missing or invalid fields. */
        internal fun parse(rawJson: String): PackManifest = try {
            val json = JSONObject(rawJson)
            PackManifest(
                packageId = json.optTrimmedString("package_id") ?: DEFAULT.packageId,
                displayName = json.optTrimmedString("display_name") ?: DEFAULT.displayName,
                primarySubject = json.optTrimmedString("primary_subject") ?: DEFAULT.primarySubject,
                version = json.optTrimmedString("version") ?: DEFAULT.version,
                databaseFile = json.optTrimmedString("database_file") ?: DEFAULT.databaseFile,
                embeddingModel = json.optTrimmedString("embedding_model") ?: DEFAULT.embeddingModel,
                embeddingDimensions = if (json.has("embedding_dimensions")) {
                    json.optInt("embedding_dimensions", DEFAULT.embeddingDimensions)
                } else {
                    DEFAULT.embeddingDimensions
                },
                rolePersona = json.optTrimmedString("role_persona") ?: DEFAULT.rolePersona,
                domainRules = json.optTrimmedString("domain_rules") ?: DEFAULT.domainRules,
                sampleQuestions = json.optTrimmedStringList("sample_questions"),
            )
        } catch (t: Throwable) {
            Log.w(TAG, "manifest.json malformed; using defaults: ${t.message}")
            DEFAULT
        }

        /** Returns the trimmed string at [key], or null when absent, blank or JSON null. */
        private fun JSONObject.optTrimmedString(key: String): String? {
            if (!has(key) || isNull(key)) return null
            return optString(key).trim().ifEmpty { null }
        }

        /** Returns the non-blank strings of the JSON array at [key] (empty if absent). */
        private fun JSONObject.optTrimmedStringList(key: String): List<String> {
            val array = optJSONArray(key) ?: return emptyList()
            return (0 until array.length())
                .mapNotNull { index -> array.optString(index).trim().ifEmpty { null } }
        }
    }
}
