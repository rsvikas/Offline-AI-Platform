from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
GRADLE = ROOT / "app/build.gradle.kts"

g = GRADLE.read_text(encoding="utf-8")

old_opts = '''    kotlinOptions {
        jvmTarget = "17"
    }'''
assert g.count(old_opts) == 1, "kotlinOptions block not found"
new_opts = '''    kotlinOptions {
        jvmTarget = "17"
        // com.llamatik:library is compiled with Kotlin 2.2 metadata; the
        // project compiler is Kotlin 1.9. This flag lets the 1.9 compiler
        // read the newer (forward-compatible) metadata of the bridge API.
        freeCompilerArgs += "-Xskip-metadata-version-check"
    }'''
g = g.replace(old_opts, new_opts)

old_dep = '''    // library:1.10.1 needs minCompileSdk=36; v2 (com.llamatik:core) needs 37.
    implementation("com.llamatik:library:1.10.1")'''
assert g.count(old_dep) == 1, "llamatik dep not found"
new_dep = '''    // library:1.10.1 needs minCompileSdk=36; v2 (com.llamatik:core) needs 37.
    // Excluded: Compose Multiplatform (we use androidx Compose) and the
    // Kotlin 2.2 stdlib (project pins Kotlin 1.9.24 stdlib).
    implementation("com.llamatik:library:1.10.1") {
        exclude(group = "org.jetbrains.compose")
        exclude(group = "org.jetbrains.kotlin")
    }'''
g = g.replace(old_dep, new_dep)

GRADLE.write_bytes(g.encode("utf-8"))
print("app/build.gradle.kts: metadata-version shim + transitive excludes applied")
print("OK")