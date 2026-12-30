@echo off
cd /d "%~dp0"
py -m pip install pyinstaller
py -m PyInstaller --noconfirm --onefile --windowed --name GOG-Downloader --icon icon.ico --add-data "icon.png;." gog_gui.py
pause
