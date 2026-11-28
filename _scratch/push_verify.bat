@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set HOSTGGUF=C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\Llama-3.2-3B-Instruct-Q4_K_M.gguf
set PKG=com.offlineai.platform
set NAME=Llama-3.2-3B-Instruct-Q4_K_M.gguf
set OUT=%~dp0push_verify.txt
set EXPECT=e4f1a04d927b09ec18eb2f233d85ecd760fc2d35cec97e37f8604d3632210d9a

echo === push 2GB to /data/local/tmp (be patient) === > "%OUT%"
"%ADB%" push "%HOSTGGUF%" /data/local/tmp/incoming.gguf >> "%OUT%" 2>&1
echo === on-device pipe into app storage === >> "%OUT%"
"%ADB%" shell "cat /data/local/tmp/incoming.gguf | run-as %PKG% sh -c 'cat > files/models/%NAME%'" >> "%OUT%" 2>&1
echo === sha256 internal (expect %EXPECT%) === >> "%OUT%"
"%ADB%" shell "run-as %PKG% sha256sum files/models/%NAME%" >> "%OUT%" 2>&1
echo === cleanup tmp === >> "%OUT%"
"%ADB%" shell "rm -f /data/local/tmp/incoming.gguf" >> "%OUT%" 2>&1
echo === force-stop + relaunch === >> "%OUT%"
"%ADB%" shell am force-stop %PKG% >> "%OUT%" 2>&1
timeout /t 2 /nobreak >nul
"%ADB%" shell input keyevent KEYCODE_WAKEUP >> "%OUT%" 2>&1
"%ADB%" shell am start -n %PKG%/.MainActivity >> "%OUT%" 2>&1
timeout /t 6 /nobreak >nul
echo === logcat after relaunch === >> "%OUT%"
"%ADB%" logcat -d -t 3000 | findstr /C:"ModelManager" /C:"ModelDownload" /C:"LlmEngine" /C:"LlmViewModel" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"