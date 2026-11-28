@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0device_check2.txt
echo === uninstall === > "%OUT%"
"%ADB%" uninstall com.offlineai.platform >> "%OUT%" 2>&1
echo === install === >> "%OUT%"
"%ADB%" install "%~dp0app\build\outputs\apk\debug\app-debug.apk" >> "%OUT%" 2>&1
echo === wakeup+unlock === >> "%OUT%"
"%ADB%" shell input keyevent KEYCODE_WAKEUP >> "%OUT%" 2>&1
"%ADB%" shell wm dismiss-keyguard >> "%OUT%" 2>&1
timeout /t 2 /nobreak >nul
echo === am start === >> "%OUT%"
"%ADB%" shell am start -W -n com.offlineai.platform/.MainActivity >> "%OUT%" 2>&1
timeout /t 5 /nobreak >nul
echo === pidof === >> "%OUT%"
"%ADB%" shell pidof com.offlineai.platform >> "%OUT%" 2>&1
echo === model dir === >> "%OUT%"
"%ADB%" shell "ls -la /sdcard/Android/data/com.offlineai.platform/files/models/ 2>/dev/null; echo none" >> "%OUT%" 2>&1
echo === logcat === >> "%OUT%"
"%ADB%" logcat -d -s ModelManager:* ModelDownload:* AndroidRuntime:E -t 500 >> "%OUT%" 2>&1
echo === done === >> "%OUT%"