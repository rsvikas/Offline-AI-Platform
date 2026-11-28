@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0model_diag.txt
set SRC=/sdcard/Android/data/com.offlineai.platform/files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
set DST=files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo === md5 staged === > "%OUT%"
"%ADB%" shell "md5sum %SRC%" >> "%OUT%" 2>&1
echo === md5 internal === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform md5sum %DST%" >> "%OUT%" 2>&1
echo === llama logs around load === >> "%OUT%"
"%ADB%" logcat -d -t 2000 | findstr /I /C:"llama" /C:"gguf" /C:"LlamaBridge" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"