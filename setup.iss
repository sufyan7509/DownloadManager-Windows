#ifndef MyVersion
  #define MyVersion "4.0"
#endif
[Setup]
AppName=My Download Manager
AppVersion={#MyVersion}
DefaultDirName={autopf}\My Download Manager
DefaultGroupName=My Download Manager
PrivilegesRequired=lowest
OutputBaseFilename=DownloadManager-Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\DownloadManager.exe
CloseApplications=force

[Tasks]
Name: desktop; Description: "Create a desktop shortcut"
Name: startup; Description: "Start with Windows (needed to catch browser downloads)"

[Files]
Source: "dist\DownloadManager\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "manifest.json"; DestDir: "{app}\extension"
Source: "background.js"; DestDir: "{app}\extension"
Source: "content.js"; DestDir: "{app}\extension"

[Icons]
Name: "{group}\My Download Manager"; Filename: "{app}\DownloadManager.exe"
Name: "{autodesktop}\My Download Manager"; Filename: "{app}\DownloadManager.exe"; Tasks: desktop
Name: "{userstartup}\My Download Manager"; Filename: "{app}\DownloadManager.exe"; Parameters: "--background"; Tasks: startup

[Run]
Filename: "{app}\DownloadManager.exe"; Description: "Open My Download Manager"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var R: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM DownloadManager.exe', '', SW_HIDE, ewWaitUntilTerminated, R);
  Result := '';
end;
