$ErrorActionPreference = "Stop"
function Check { if ($LASTEXITCODE -ne 0) { throw "Build step failed" } }

pip install "yt-dlp[default]" pyinstaller pillow customtkinter; Check
python make_icon.py; Check
pyinstaller --onedir --noconsole --name DownloadManager --icon icon.ico --collect-all yt_dlp_ejs --collect-all customtkinter app.py; Check
choco install innosetup --version=6.3.3 --allow-downgrade -y; Check
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DMyVersion=4.$env:GITHUB_RUN_NUMBER" setup.iss; Check
