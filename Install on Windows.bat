@echo off
rem Employment Blaster: one-time install on Windows.
rem Builds the Python environment here and puts a shortcut on the Desktop.
cd /d "%~dp0"
where python >nul 2>nul || (echo Python is not installed. Get it from https://www.python.org/downloads/ ^(tick "Add to PATH"^) and run this again. & pause & exit /b 1)
echo 1/3  Python environment
if not exist ".venv\Scripts\python.exe" python -m venv .venv
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt || (echo Installing the packages failed. & pause & exit /b 1)
echo 2/3  Desktop shortcut
> "start.bat" echo @echo off
>> "start.bat" echo cd /d "%%~dp0"
>> "start.bat" echo start "" /min ".venv\Scripts\pythonw.exe" app.py
>> "start.bat" echo timeout /t 4 /nobreak ^>nul
>> "start.bat" echo start "" http://127.0.0.1:8731
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Employment Blaster.lnk');$s.TargetPath='%~dp0start.bat';$s.WorkingDirectory='%~dp0';$s.IconLocation='%~dp0assets\icon.ico';$s.WindowStyle=7;$s.Save()"
echo 3/3  Starting
call start.bat
echo Done. Employment Blaster is on your Desktop. To stop it, press Quit in the app.
pause
