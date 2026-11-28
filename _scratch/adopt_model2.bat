@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0adopt_model2.txt
set SRC=/sdcard/Android/data/com.offlineai.platform/files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
set DST=files/models/Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo === pipe copy (2GB, be patient) === > "%OUT%"
"%ADB%" shell "cat '%SRC%' | run-as com.offlineai.platform sh -c 'cat > %DST%'" >> "%OUT%" 2>&1
echo === verify internal === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform ls -la files/models/" >> "%OUT%" 2>&1
echo === internal magic === >> "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform sh -c 'head -c 4 %DST%; echo'" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"