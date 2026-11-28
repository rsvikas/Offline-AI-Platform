import re
import sys

xml = open("ui_main.xml", encoding="utf-8", errors="replace").read()
nodes = re.findall(r"<node[^>]*>", xml)


def bounds_of(node):
    m = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
    return tuple(map(int, m.groups())) if m else None


targets = []
for n in nodes:
    label = None
    for key in ("content-desc=", 'text="'):
        i = n.find(key)
        if i >= 0:
            label = n[i:i + 40]
            break
    if label and ("Ask AI" in n or "Send" in n or "EditText" in n or "Ask a question" in n):
        targets.append((label, bounds_of(n)))

out = []
for label, b in targets:
    out.append(f"{label} bounds={b}")
    if b and ("Ask AI" in label):
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        out.append(f"ASK_AI_CENTER {cx} {cy}")
    if b and ("Send" in label and "Button" in n):
        cx, cy = (b[0] + b[2]) // 2, (b[1] + b[3]) // 2
        out.append(f"SEND_CENTER {cx} {cy}")

open("ui_targets.txt", "w", encoding="utf-8").write("\n".join(out) if out else "no targets found")
print("done", len(targets))