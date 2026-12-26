$ErrorActionPreference = "Stop"
function Check { if ($LASTEXITCODE -ne 0) { throw "Build step failed" } }

pip install "yt-dlp[default]" pyinstaller pillow customtkinter pystray; Check
python make_icon.py; Check
"VERSION = '4.$env:GITHUB_RUN_NUMBER'`nREPO = '$env:GITHUB_REPOSITORY'" | Set-Content version.py -Encoding utf8
pyinstaller --onedir --noconsole --name DownloadManager --icon icon.ico --add-data "icon.ico;." --add-data "logo.png;." --hidden-import pystray._win32 --collect-all yt_dlp_ejs --collect-all customtkinter app.py; Check
choco install innosetup --version=6.3.3 --allow-downgrade -y; Check
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DMyVersion=4.$env:GITHUB_RUN_NUMBER" setup.iss; Check
if ($env:GH_TOKEN) {
  gh release create "v4.$env:GITHUB_RUN_NUMBER" Output/DownloadManager-Setup.exe --title "MyDM 4.$env:GITHUB_RUN_NUMBER" --notes "Windows setup"; Check
}
