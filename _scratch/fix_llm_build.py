from pathlib import Path

GRADLE = Path(r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\app\build.gradle.kts")

g = GRADLE.read_text(encoding="utf-8")
n = g.count('implementation("com.llamatik:core:2.2.0")')
print(f"llamatik 2.2.0 occurrences: {n}")
g = g.replace('implementation("com.llamatik:core:2.2.0")',
              'implementation("com.llamatik:core:2.0.0")')
dup = 'implementation("com.llamatik:core:2.0.0")\n    implementation("com.llamatik:core:2.0.0")\n'
while dup in g:
    g = g.replace(dup, 'implementation("com.llamatik:core:2.0.0")\n')
GRADLE.write_bytes(g.encode("utf-8"))
final = GRADLE.read_text(encoding="utf-8").count('com.llamatik:core:2.0.0')
print(f"final llamatik:core:2.0.0 occurrences: {final}")
assert final == 1, "expected exactly one llamatik dependency"
print("GRADLE OK")