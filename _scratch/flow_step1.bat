@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0flow_step1.txt
echo === pidof === > "%OUT%"
"%ADB%" shell pidof com.offlineai.platform >> "%OUT%" 2>&1
echo === logcat tail === >> "%OUT%"
"%ADB%" logcat -d -t 3000 | findstr /C:"ModelManager" /C:"ModelDownload" /C:"LlmEngine" /C:"LlmViewModel" >> "%OUT%" 2>&1
echo === ui dump === >> "%OUT%"
"%ADB%" shell uiautomator dump /sdcard/ui_main.xml >> "%OUT%" 2>&1
"%ADB%" pull /sdcard/ui_main.xml "%~dp0ui_main.xml" >> "%OUT%" 2>&1
echo === done === >> "%OUT%"