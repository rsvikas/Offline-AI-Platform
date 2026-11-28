from pathlib import Path

ROOT = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform")
SCREEN = ROOT / "app/src/main/java/com/offlineai/platform/ui/documents/DocumentsScreen.kt"
VM = ROOT / "app/src/main/java/com/offlineai/platform/ui/documents/DocumentsViewModel.kt"

def load(p):
    data = p.read_bytes().decode("utf-8")
    return data, ("\r\n" if "\r\n" in data else "\n")

def first(lines, pred, start=0):
    for k in range(start, len(lines)):
        if pred(lines[k]):
            return k
    raise SystemExit("MARKER NOT FOUND")

# ---- DocumentsScreen.kt ----
text, nl = load(SCREEN)
lines = text.splitlines(keepends=True)

# 1) drop the activity-result imports
lines = [l for l in lines if not (
    l.strip().startswith("import androidx.activity.compose.rememberLauncherForActivityResult")
    or l.strip().startswith("import androidx.activity.result.contract.ActivityResultContracts"))]

# 2) add TextOverflow import after LocalContext
i = first(lines, lambda l: l.strip().startswith("import androidx.compose.ui.platform.LocalContext"))
lines.insert(i + 1, "import androidx.compose.ui.text.style.TextOverflow" + nl)

# 3) replace importLauncher block with query state
i = first(lines, lambda l: "val importLauncher" in l)
j = first(lines, lambda l: l.strip() == "}", i)
assert lines[j + 1].strip() == "", "expected blank line after launcher block"
del lines[i:j + 2]
lines.insert(i, "    val query by viewModel.query.collectAsState()" + nl + nl)

# 4) insert the search field at the top of the Column, then remove the Button block
i = first(lines, lambda l: "verticalArrangement = Arrangement.spacedBy(16.dp)" in l)
i = first(lines, lambda l: l.strip() == ") {", i)
block = [
    "        OutlinedTextField(" + nl,
    "            value = query," + nl,
    "            onValueChange = viewModel::onQueryChanged," + nl,
    '            label = { Text("Search documents") },' + nl,
    "            singleLine = true," + nl,
    "            modifier = Modifier.fillMaxWidth()" + nl,
    "        )" + nl,
    nl,
]
lines[i + 1:i + 1] = block
b = first(lines, lambda l: "Button(onClick = { importLauncher.launch" in l)
assert lines[b + 2].strip() == "}", "unexpected Button block shape"
assert lines[b + 3].strip() == "", "expected blank line after Button block"
del lines[b:b + 4]

# 5) empty-state copy
for k, l in enumerate(lines):
    if "No documents imported yet" in l:
        lines[k] = l.replace("No documents imported yet", "No documents found")

out = "".join(lines)
assert "rememberLauncherForActivityResult" not in out, "launcher import still present"
assert "importDocument" not in out, "importDocument call still present"
assert "OutlinedTextField(" in out and "viewModel::onQueryChanged" in out
assert "TextOverflow" in out and "No documents found" in out
SCREEN.write_bytes(out.encode("utf-8"))
print("SCREEN OK")

# ---- DocumentsViewModel.kt ----
text, nl = load(VM)
lines = text.splitlines(keepends=True)
s = first(lines, lambda l: "fun importDocument" in l)
e = first(lines, lambda l: l.strip() == "}", s)
if lines[e + 1].strip() == "":
    del lines[s:e + 2]
else:
    del lines[s:e + 1]
out = "".join(lines)
assert "importDocument" not in out, "importDocument still present"
assert "searchKeywords(query, 5)" in out, "searchKeywords wiring missing"
VM.write_bytes(out.encode("utf-8"))
print("VM OK")