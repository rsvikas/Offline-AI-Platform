import os
import zipfile

before = 178213141  # 4-ABI build, no model
apk = r"app/build/outputs/apk/debug/app-debug.apk"
after = os.path.getsize(apk)
z = zipfile.ZipFile(apk)
names = z.namelist()
abis = sorted({n.split("/")[1] for n in names if n.startswith("lib/")})
model = [n for n in names if n.endswith(".onnx")]
vocab = [n for n in names if n.endswith("vocab.txt")]
print(f"APK before (4 ABIs, no model): {before:,} bytes ({before/1024/1024:.1f} MB)")
print(f"APK after  (arm64 + model):    {after:,} bytes ({after/1024/1024:.1f} MB)")
print(f"delta:                         {after - before:+,} bytes ({(after - before)/1024/1024:+.1f} MB)")
print("native lib ABIs:", abis)
print("model asset:", model)
print("vocab asset:", vocab)