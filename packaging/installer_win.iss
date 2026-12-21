[Setup]
AppName=J.A.R.V.I.S.
AppVersion=1.0.0
AppPublisher=J.A.R.V.I.S. Open Source Contributors
DefaultDirName={localappdata}\Programs\JARVIS
DefaultGroupName=J.A.R.V.I.S.
OutputDir=..\dist
OutputBaseFilename=JARVIS-Windows-Setup
Compression=lzma
SolidCompression=yes
PrivilegesRequired=lowest

[Files]
Source: "..\dist\JARVIS-Windows.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\SETUP.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\J.A.R.V.I.S."; Filename: "{app}\JARVIS-Windows.exe"
Name: "{autodesktop}\J.A.R.V.I.S."; Filename: "{app}\JARVIS-Windows.exe"
Name: "{userstartup}\J.A.R.V.I.S."; Filename: "{app}\JARVIS-Windows.exe"; Tasks: startup

[Tasks]
Name: "startup"; Description: "Launch J.A.R.V.I.S. automatically when I sign in to Windows"; Flags: unchecked

[Run]
Filename: "{app}\JARVIS-Windows.exe"; Description: "Launch J.A.R.V.I.S."; Flags: nowait postinstall skipifsilent
