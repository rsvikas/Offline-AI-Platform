from pathlib import Path

VM = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\app\src\main\java\com\offlineai\platform\ui\documents\DocumentsViewModel.kt")

src = VM.read_text(encoding="utf-8")
old = "val chunks = documentRepository.searchKeywords(query, 5)"
assert src.count(old) == 1, "searchKeywords call not found in DocumentsViewModel"
src = src.replace(old, "val chunks = documentRepository.searchHybrid(query, 5)")
VM.write_bytes(src.encode("utf-8"))
print("patched DocumentsViewModel: search bar now drives searchHybrid (FTS4 + semantic + RRF)")