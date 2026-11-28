@echo off
set R=C:\Users\vikas\Documents\Business idea\Offline-AI-Platform
set OUT=%R%\aar_probe.txt
echo probe start > "%OUT%"
for %%V in (1.7.2 1.6.1 1.0.0) do (
  curl -sS -L -o "%R%\probe_%%V.aar" "https://repo1.maven.org/maven2/com/llamatik/library-android/%%V/library-android-%%V.aar" >> "%OUT%" 2>&1
  python -c "import zipfile,sys; z=zipfile.ZipFile(r'%R%\probe_%%V.aar'); m=z.read('META-INF/com/android/build/gradle/aar-metadata.properties').decode(); val=[l for l in m.splitlines() if l.startswith('minCompileSdk=')]; print('%%V -> ' + (val[0] if val else 'no-metadata'))" >> "%OUT%" 2>&1
)
echo DONE >> "%OUT%"