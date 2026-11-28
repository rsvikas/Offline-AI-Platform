@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0device_check.txt
echo === pidof === > "%OUT%"
"%ADB%" shell pidof com.offlineai.platform >> "%OUT%" 2>&1
echo === model dir === >> "%OUT%"
"%ADB%" shell "ls -la /sdcard/Android/data/com.offlineai.platform/files/models/ 2>/dev/null; echo none" >> "%OUT%" 2>&1
echo === logcat === >> "%OUT%"
"%ADB%" logcat -d -s ModelManager:* ModelDownload:* AndroidRuntime:E -t 300 >> "%OUT%" 2>&1
echo === done === >> "%OUT%"