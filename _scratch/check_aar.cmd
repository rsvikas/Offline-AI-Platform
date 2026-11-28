@echo off
set R=C:\Users\vikas\Documents\Business idea\Offline-AI-Platform
curl -sS -L -o "%R%\llam_lib.aar" "https://repo1.maven.org/maven2/com/llamatik/library-android/1.10.1/library-android-1.10.1.aar"
if not exist "%R%\llam_lib.aar" echo DOWNLOAD FAILED > "%R%\aar_meta.txt" & exit /b 1
echo AAR size: >> "%R%\aar_meta.txt"
for %%F in ("%R%\llam_lib.aar") do echo %%~zF >> "%R%\aar_meta.txt"
powershell -NoProfile -Command "Expand-Archive -LiteralPath '%R%\llam_lib.aar' -DestinationPath '%R%\llam_lib_x' -Force"
type "%R%\llam_lib_x\META-INF\com\android\build\gradle\aar-metadata.properties" >> "%R%\aar_meta.txt" 2>&1
dir /b "%R%\llam_lib_x\jni" >> "%R%\aar_meta.txt" 2>&1
echo DONE >> "%R%\aar_meta.txt"