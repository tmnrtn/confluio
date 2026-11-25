; Windows installer for confluio (Inno Setup 6). Built by .github/workflows/build.yml:
;   iscc /DAppVersion=0.1.0 installer\confluio.iss
; from the PyInstaller one-folder build in dist\confluio.
;
; Installs per user (%LOCALAPPDATA%\Programs\confluio) so no admin rights are
; needed; the first page offers an all-users install for those who have them.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; Never change AppId: it's how upgrades and the uninstaller find the install
AppId={{5D59715A-7B07-4924-941E-BD2FE9E46DDD}
AppName=confluio
AppVersion={#AppVersion}
AppVerName=confluio {#AppVersion}
AppPublisher=Tom Norton
AppPublisherURL=https://github.com/tmnrtn/confluio
DefaultDirName={autopf}\confluio
DefaultGroupName=confluio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=confluio-setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\confluio.exe
UninstallDisplayName=confluio

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\confluio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

; An upgrade replaces the whole folder, so files dropped by a newer build don't linger
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\confluio"; Filename: "{app}\confluio.exe"
Name: "{autodesktop}\confluio"; Filename: "{app}\confluio.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\confluio.exe"; Description: "{cm:LaunchProgram,confluio}"; Flags: nowait postinstall skipifsilent
