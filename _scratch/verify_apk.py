import os
import zipfile

before = int(open("apksz_before.txt").read())
apk = r"app/build/outputs/apk/debug/app-debug.apk"
after = os.path.getsize(apk)
z = zipfile.ZipFile(apk)
names = z.namelist()
db = [n for n in names if n.endswith("databases/knowledge.db")]
bak = [n for n in names if "knowledge.db.backup" in n]

print(f"APK before: {before:,} bytes")
print(f"APK after:  {after:,} bytes")
print(f"delta:      {after - before:,} bytes ({(after - before) / 1024 / 1024:.1f} MB)")
print("knowledge.db in APK:", db)
print("backup in APK:", bak if bak else "NONE (removed)")
print("total entries:", len(names))