@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0stability_check.txt
set SRC=/sdcard/Android/data/com.offlineai.platform/files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo === md5 read 1 === > "%OUT%"
"%ADB%" shell "md5sum %SRC%" >> "%OUT%" 2>&1
timeout /t 5 /nobreak >nul
echo === md5 read 2 === >> "%OUT%"
"%ADB%" shell "md5sum %SRC%" >> "%OUT%" 2>&1
echo === ls === >> "%OUT%"
"%ADB%" shell "ls -la /sdcard/Android/data/com.offlineai.platform/files/models/" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"