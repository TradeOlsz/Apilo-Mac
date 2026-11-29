[Setup]
AppId={{7B4E5E23-3D5D-4C41-A8A2-6F1A60A0B560}
AppName=PackPilot
AppVersion=72.0
DefaultDirName={autopf}\PackPilot
DefaultGroupName=PackPilot
OutputDir=output
OutputBaseFilename=PackPilot_Setup_v72
SetupIconFile=..\branding\PackPilot.ico
UninstallDisplayIcon={app}\PackPilot.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin

[Files]
Source: "..\dist\PackPilot\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\source\Apilo_Automat_v9_chrome\chrome_extension\*"; DestDir: "{userappdata}\ApiloAutomat\chrome_extension"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\PackPilot"; Filename: "{app}\PackPilot.exe"
Name: "{autodesktop}\PackPilot"; Filename: "{app}\PackPilot.exe"; IconFilename: "{app}\PackPilot.exe"

[Run]
Filename: "{app}\PackPilot.exe"; Description: "Uruchom PackPilot"; Flags: postinstall nowait skipifsilent
