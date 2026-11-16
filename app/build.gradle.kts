plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.jetbrains.kotlin.android)
    alias(libs.plugins.ksp)
    alias(libs.plugins.hilt)
    // Add baseline profile plugin for app module
    alias(libs.plugins.baselineprofile)
}

android {
    namespace = "com.offlineai.platform"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.offlineai.platform"
        minSdk = 26
        targetSdk = 34
        versionCode = 1
        versionName = "1.0"

        ndk {
            // The debug APK carried ORT native libs for 4 ABIs (~130 MB of the APK).
            // The Pixel 9 test device is arm64-v8a; strip the other three.
            abiFilters += listOf("arm64-v8a")
        }

        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        vectorDrawables {
            useSupportLibrary = true
        }
    }

    buildTypes {
        release {
            signingConfig = signingConfigs.getByName("debug")
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
        // com.llamatik:library is compiled with Kotlin 2.2 metadata; the
        // project compiler is Kotlin 1.9. This flag lets the 1.9 compiler
        // read the newer (forward-compatible) metadata of the bridge API.
        freeCompilerArgs += "-Xskip-metadata-version-check"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    composeOptions {
        kotlinCompilerExtensionVersion = "1.5.3"
    }
    packaging {
        resources {
            excludes += "/META-INF/{AL2.0,LGPL2.1}"
        }
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.material.icons.extended)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(project(":core:database"))
    implementation(project(":core:document-engine"))
    implementation(project(":core:model-manager"))
    implementation(project(":core:telemetry"))
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.7.3")
    
    // Profile installer for ART optimization
    implementation(libs.profileinstaller)
    
    // Room dependencies
    implementation(libs.room.runtime)
    implementation(libs.room.ktx)
    ksp(libs.room.compiler)
    
    // Hilt
    implementation(libs.hilt.android)
    implementation(libs.hilt.navigation.compose)
    ksp(libs.hilt.compiler)
    
    // Navigation
    implementation(libs.androidx.navigation.compose)
    
    // WorkManager for telemetry
    implementation(libs.work.runtime.ktx)

    // ONNX Runtime for on-device embeddings (all-MiniLM-L6-v2)
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.31.1")

    // llama.cpp prebuilt Android wrapper (GGUF inference, no CMake).
    // library:1.10.1 needs minCompileSdk=36; v2 (com.llamatik:core) needs 37.
    // Excluded: Compose Multiplatform (we use androidx Compose) and the
    // Kotlin 2.2 stdlib (project pins Kotlin 1.9.24 stdlib).
    implementation("com.llamatik:library:1.10.1") {
        exclude(group = "org.jetbrains.compose")
        exclude(group = "org.jetbrains.kotlin")
    }

    // Test dependencies
    testImplementation(libs.junit)
    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.test.espresso.core)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.compose.ui.test.junit4)
    debugImplementation(libs.androidx.compose.ui.tooling)
    debugImplementation(libs.androidx.compose.ui.test.manifest)
}
