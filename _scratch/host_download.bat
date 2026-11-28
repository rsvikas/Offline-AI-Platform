@echo off
set OUT=%~dp0host_download.txt
set URL=https://huggingface.co/lmstudio-community/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf
set DST=%~dp0Llama-3.2-3B-Instruct-Q4_K_M.gguf
echo === download start %date% %time% === > "%OUT%"
curl -L --retry 3 -o "%DST%" "%URL%" >> "%OUT%" 2>&1
echo === sha256 === >> "%OUT%"
certutil -hashfile "%DST%" SHA256 >> "%OUT%" 2>&1
echo === size === >> "%OUT%"
for %%F in ("%DST%") do echo %%~zF >> "%OUT%"
echo === done %date% %time% === >> "%OUT%"