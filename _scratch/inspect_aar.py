import zipfile

aar = r"C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\llam_lib.aar"
z = zipfile.ZipFile(aar)
names = z.namelist()
meta = z.read("META-INF/com/android/build/gradle/aar-metadata.properties").decode("utf-8")
print("=== aar-metadata.properties ===")
print(meta)
print("=== jni ABIs ===")
abis = sorted(set(n.split("/")[1] for n in names if n.startswith("jni/") and n.count("/") >= 2))
print(abis)
print("=== so files (first 10) ===")
so = [n for n in names if n.endswith(".so")]
for n in so[:10]:
    print(n, z.getinfo(n).file_size)
print("DONE")