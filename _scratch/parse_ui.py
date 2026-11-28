import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
import re

xml = open(sys.argv[1] if len(sys.argv) > 1 else "ui2.xml", encoding="utf-8", errors="replace").read()
nodes = re.findall(r"<node[^>]*>", xml)
print("nodes:", len(nodes))

def attr(node, name):
    m = re.search(name + r'="([^"]*)"', node)
    return m.group(1) if m else ""

def center(bounds):
    m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
    if not m:
        return None
    x1, y1, x2, y2 = map(int, m.groups())
    return (x1 + x2) // 2, (y1 + y2) // 2

target = None
for n in nodes:
    cls, text, bounds = attr(n, "class"), attr(n, "text"), attr(n, "bounds")
    if not bounds:
        continue
    label = text[:60]
    if cls.endswith("EditText") or "Search documents" in text:
        print(f"FIELD? class={cls} text='{label}' bounds={bounds} center={center(bounds)}")
        if target is None and cls.endswith("EditText"):
            target = center(bounds)

for n in nodes:
    t, b = attr(n, "text"), attr(n, "bounds")
    if t and b:
        print(f"text='{t[:70]}' bounds={b}")

print("TAP_TARGET:", target)
if not target:
    sys.exit("no EditText found")