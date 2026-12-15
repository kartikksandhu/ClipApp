; Inno Setup script -> Output\ClipApp-Setup.exe
#define AppName "ClipApp"
#ifndef AppVersion
#define AppVersion "0.3.0"
#endif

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
SetupIconFile=..\assets\logo.ico

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: checkedonce

[Files]
Source: "..\dist\ClipApp\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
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

[Code]
function HasWebView2Key(RootKey: Integer; const SubKey: String): Boolean;
var
  Ver: String;
begin
  Result := RegQueryStringValue(RootKey, SubKey, 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0');
end;

function IsWebView2Installed(): Boolean;
begin
  Result :=
    HasWebView2Key(HKEY_LOCAL_MACHINE, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    HasWebView2Key(HKEY_LOCAL_MACHINE, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') or
    HasWebView2Key(HKEY_CURRENT_USER, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  SetupPath: String;
  ResultCode: Integer;
begin
  if (CurStep = ssPostInstall) and (not IsWebView2Installed()) then
  begin
    WizardForm.StatusLabel.Caption := 'Installing Microsoft Edge WebView2 Runtime...';
    SetupPath := ExpandConstant('{tmp}\MicrosoftEdgeWebView2Setup.exe');
    try
      DownloadTemporaryFile('https://go.microsoft.com/fwlink/p/?LinkId=2124703', 'MicrosoftEdgeWebView2Setup.exe', '', nil);
      if FileExists(SetupPath) then
      begin
        if not Exec(SetupPath, '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
          Log('WebView2 installer failed to launch: ' + IntToStr(ResultCode))
        else
          Log('WebView2 installer finished with code: ' + IntToStr(ResultCode));
      end;
    except
      Log('WebView2 download failed (offline or blocked); ClipApp will use fallback window if needed.');
    end;
  end;
end;
