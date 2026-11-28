from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
GRADLE = ROOT / "app/build.gradle.kts"
PROPS = ROOT / "gradle.properties"
ENGINE = ROOT / "app/src/main/java/com/offlineai/platform/llm/LlamaCppEngine.kt"

# 1) app compileSdk 34 -> 36 (llamatik AARs require minCompileSdk=36)
g = GRADLE.read_text(encoding="utf-8")
n = g.count("compileSdk = 34")
print(f"compileSdk = 34 occurrences: {n}")
assert n == 1, "expected exactly one compileSdk line"
g = g.replace("compileSdk = 34", "compileSdk = 36")

old_dep = 'implementation("com.llamatik:core:2.0.0")'
assert g.count(old_dep) == 1, "llamatik dep line not found"
g = g.replace(old_dep, 'implementation("com.llamatik:library:1.10.1")')
g = g.replace(
    "// 2.0.0 because 2.2.0 requires compileSdk 37 (project is pinned to 34).",
    "// library:1.10.1 needs minCompileSdk=36; v2 (com.llamatik:core) needs 37.",
)
GRADLE.write_bytes(g.encode("utf-8"))
print("app/build.gradle.kts: compileSdk=36 + com.llamatik:library:1.10.1")

# 2) gradle.properties: allow compileSdk above AGP 8.2's recommended max
p = PROPS.read_text(encoding="utf-8")
if "android.suppressUnsupportedCompileSdk" not in p:
    p = p.rstrip("\n") + "\n# AGP 8.2.0 officially recommends up to compileSdk 34; the prebuilt\n" \
        "# com.llamatik:library AAR (llama.cpp) requires compiling against SDK 36.\n" \
        "android.suppressUnsupportedCompileSdk=36\n"
    PROPS.write_bytes(p.encode("utf-8"))
    print("gradle.properties: suppressUnsupportedCompileSdk=36 added")
else:
    print("gradle.properties: suppression already present")

# 3) v1.x package: com.llamatik.library.platform (v2 used com.llamatik.core.platform)
e = ENGINE.read_text(encoding="utf-8")
assert e.count("import com.llamatik.core.platform.GenStream") == 1
assert e.count("import com.llamatik.core.platform.LlamaBridge") == 1
e = e.replace("import com.llamatik.core.platform.GenStream", "import com.llamatik.library.platform.GenStream")
e = e.replace("import com.llamatik.core.platform.LlamaBridge", "import com.llamatik.library.platform.LlamaBridge")
ENGINE.write_bytes(e.encode("utf-8"))
print("LlamaCppEngine.kt: imports switched to com.llamatik.library.platform")
print("ALL OK")