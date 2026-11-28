from pathlib import Path

MAIN = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\app\src\main\java\com\offlineai\platform\MainActivity.kt")

with open(MAIN, "r", encoding="utf-8", newline="") as f:
    t = f.read()
NL = "\r\n" if "\r\n" in t else "\n"

replacements = [
    # 1) Import the new screen
    (
        "import com.offlineai.platform.ui.documents.DocumentsScreen",
        "import com.offlineai.platform.ui.documents.DocumentListScreen\n"
        "import com.offlineai.platform.ui.documents.DocumentsScreen",
    ),
    # 2) Pass the library navigation callback
    (
        "                                DocumentsScreen(\n"
        "                                    onNavigateToAnswer = { navController.navigate(\"answer\") }\n"
        "                                )",
        "                                DocumentsScreen(\n"
        "                                    onNavigateToAnswer = { navController.navigate(\"answer\") },\n"
        "                                    onNavigateToLibrary = { navController.navigate(\"library\") }\n"
        "                                )",
    ),
    # 3) Add the "library" route before the answer route
    (
        "                        // Route hosting the AI answer/chat screen.",
        "                        // On-demand full document list (Library screen).\n"
        "                        composable(\"library\") {\n"
        "                            DocumentListScreen(onBack = { navController.popBackStack() })\n"
        "                        }\n"
        "                        // Route hosting the AI answer/chat screen.",
    ),
]

for old, new in replacements:
    old_n = old.replace("\n", NL)
    new_n = new.replace("\n", NL)
    assert t.count(old_n) == 1, f"anchor not unique: {old[:70]!r}"
    t = t.replace(old_n, new_n)

with open(MAIN, "w", encoding="utf-8", newline="") as f:
    f.write(t)

final = MAIN.read_text(encoding="utf-8")
assert 'composable("library")' in final, "library route missing"
assert "onNavigateToLibrary" in final, "library callback missing"
assert "DocumentListScreen" in final, "import missing"
assert final.count("{") == final.count("}"), "unbalanced braces"
print("MainActivity.kt patched; braces balanced:", final.count("{"))