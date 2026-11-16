# Keep native JNI methods for LLM engine
-keepclasseswithmembernames class com.offlineai.platform.core.document.engine.llm.NativeLlmEngine {
    native <methods>;
}

# Keep Room database entities
-keep class com.offlineai.platform.core.database.entities.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep telemetry event classes
-keep class com.offlineai.platform.core.telemetry.TelemetryEvent {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep serialization structures for telemetry
-keep class com.offlineai.platform.core.telemetry.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep all classes related to data models
-keep class com.offlineai.platform.core.document.engine.models.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep Hilt generated classes
-dontwarn dagger.hilt.**
-keep class dagger.hilt.** {
    <fields>;
    <init>(..);
    public <methods>;
}
-keep class * {
    @dagger.hilt.** <methods>;
}
-keep class * {
    @dagger.** <methods>;
}

# Keep Parcelable implementations
-keep class * implements android.os.Parcelable {
    public static final android.os.Parcelable$Creator *;
}

# Keep Kotlin metadata
-keepattributes *Annotation*
-keepattributes Signature
-keepattributes EnclosingMethod

# Preserve generated Hilt classes
-keep class * {
    @dagger.hilt.internal.processor.internal.* *;
}

# Keep WorkManager classes
-keep class androidx.work.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep Room database related classes
-keep class androidx.room.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep Jetpack Compose related classes
-keep class androidx.compose.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep AndroidX Compose UI classes
-keep class androidx.compose.ui.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep core Android classes
-keep class android.** {
    <fields>;
    <init>(..);
    public <methods>;
}

# Keep application and activity classes
-keep class com.offlineai.platform.** {
    <fields>;
    <init>(..);
    public <methods>;
}