@echo off
setlocal
set P=C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\Llama-3.2-3B-Instruct-Q4_K_M.gguf
set OUT=C:\Users\vikas\Documents\Business idea\Offline-AI-Platform\host_prog.txt
if exist "%P%" (for %%F in ("%P%") do echo %%~zF bytes on host > "%OUT%") else echo not started > "%OUT%"