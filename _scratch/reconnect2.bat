@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0reconnect2.txt
echo === mdns === > "%OUT%"
"%ADB%" mdns services >> "%OUT%" 2>&1
echo === connect === >> "%OUT%"
"%ADB%" connect 192.168.0.101:35705 >> "%OUT%" 2>&1
timeout /t 3 /nobreak >nul
echo === devices === >> "%OUT%"
"%ADB%" devices >> "%OUT%" 2>&1
echo === done === >> "%OUT%"