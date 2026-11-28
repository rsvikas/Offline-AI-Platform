@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0adopt_model.txt
set SRC=/sdcard/Android/data/com.offlineai.platform/files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
set DST=files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo === gguf magic check === > "%OUT%"
"%ADB%" shell "head -c 4 %SRC%; echo" >> "%OUT%" 2>&1
echo === mkdir === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform mkdir -p files/models" >> "%OUT%" 2>&1
echo === copy (2GB, be patient) === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform cp %SRC% %DST%" >> "%OUT%" 2>&1
echo === verify internal === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform ls -la files/models/" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"