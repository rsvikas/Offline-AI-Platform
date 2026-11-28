@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0sha_diag.txt
set SRC=/sdcard/Android/data/com.offlineai.platform/files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
set DST=files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo expected sha256 (HF LFS oid): e4f1a04d927b09ec18eb2f233d85ecd760fc2d35cec97e37f8604d3632210d9a > "%OUT%"
echo === sha256 staged === >> "%OUT%"
"%ADB%" shell "sha256sum %SRC%" >> "%OUT%" 2>&1
echo === sha256 internal === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform sha256sum %DST%" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"