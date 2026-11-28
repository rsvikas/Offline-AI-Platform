@echo off
set ADB=C:\Users\vikas\AppData\Local\Android\Sdk\platform-tools\adb.exe
set OUT=%~dp0device_check3.txt
echo === prefs === > "%OUT%"
"%ADB%" shell "run-as com.offlineai.platform ls shared_prefs/ 2>/dev/null; run-as com.offlineai.platform cat shared_prefs/llm_model_prefs.xml 2>/dev/null; echo no-prefs" >> "%OUT%" 2>&1
echo === staged file snapshot 1 === >> "%OUT%"
"%ADB%" shell "ls -la /sdcard/Android/data/com.offlineai.platform/files/models/" >> "%OUT%" 2>&1
timeout /t 6 /nobreak >nul
echo === staged file snapshot 2 === >> "%OUT%"
"%ADB%" shell "ls -la /sdcard/Android/data/com.offlineai.platform/files/models/" >> "%OUT%" 2>&1
echo === download manager === >> "%OUT%"
"%ADB%" shell "dumpsys download | grep -iE 'offlineai|Llama|title=' | head -20" >> "%OUT%" 2>&1
echo === logcat ModelManager === >> "%OUT%"
"%ADB%" logcat -d -s ModelManager:* ModelDownload:* -t 500 >> "%OUT%" 2>&1
echo === done === >> "%OUT%"