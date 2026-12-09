; Inno Setup script -> Output\ClipApp-Setup.exe
#define AppName "ClipApp"
#define AppVersion "0.2.0"

[Setup]
AppId={{B7C1F3E2-5A64-4C8E-9D21-3F0E6A9C7D11}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
OutputBaseFilename=ClipApp-Setup
OutputDir=..\Output
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
DisableProgramGroupPage=yes
UninstallDisplayName={#AppName}

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: checkedonce

[Files]
Source: "..\dist\ClipApp\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\THIRD_PARTY_NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\ClipApp.exe"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\ClipApp.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\ClipApp.exe"; Description: "Start ClipApp"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; user data (models, settings) lives in %LOCALAPPDATA%\ClipApp and is kept on purpose
Type: filesandordirs; Name: "{app}"
