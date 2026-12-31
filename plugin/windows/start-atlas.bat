@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
start "" /B wscript.exe //B //Nologo "%SCRIPT_DIR%start-atlas-hidden.vbs" %*
endlocal
