; Installer for LE Audio for Windows (Inno Setup 6.3+ / 7).
; Built by scripts\build_app.ps1, which defines AppVersion, AppSource (the app
; folder it assembled) and OutputDir. docs\INSTALL.md explains the choices.
;
; Per machine (Program Files, one UAC prompt): the card-mode scheduled tasks
; run the bundled Python with highest privileges, so its files must not be
; writable by the user. Data stays per user in %LOCALAPPDATA%.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef AppSource
  #error AppSource (the app folder from scripts\build_app.ps1) is not defined
#endif
#ifndef OutputDir
  #define OutputDir "..\build\installer"
#endif
#define AppName "LE Audio for Windows"
#define TrayParams "-m leaudio.tray"

[Setup]
AppId={{FE090909-34FD-400B-9163-70B9E4538379}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppComments=Low-latency LE Audio headphones on Windows
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
; Always Program Files: a folder elsewhere (C:\Apps, D:\...) usually lets every
; user change files, and then the app would get no prompt-free card switches
; (card_mode.tasks_allowed checks the folder's permissions at run time too).
DisableDirPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputDir={#OutputDir}
OutputBaseFilename=LE-Audio-for-Windows-{#AppVersion}-setup
SetupIconFile={#AppSource}\app.ico
UninstallDisplayIcon={app}\app.ico
UninstallDisplayName={#AppName}
InfoBeforeFile=before-install.txt
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; The tray is stopped by PrepareToInstall / the uninstall clean-up instead.
CloseApplications=no
RestartApplications=no

[InstallDelete]
; A new version replaces the whole runtime, so no package of the old one stays.
Type: filesandordirs; Name: "{app}\python"

[UninstallDelete]
; Log and result of the elevated card-mode switch (paths.ADMIN_DIR).
Type: filesandordirs; Name: "{app}\card-mode"

[Files]
Source: "{#AppSource}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\python\pythonw.exe"; Parameters: "{#TrayParams}"; \
  WorkingDir: "{app}"; IconFilename: "{app}\app.ico"; Comment: "Low-latency LE Audio headphones on Windows"

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: "{#TrayParams}"; WorkingDir: "{app}"; \
  Description: "Start {#AppName} (opens the setup guide)"; Flags: postinstall nowait skipifsilent runasoriginaluser

[UninstallRun]
; Quit the tray, offer to give the card back to Windows Bluetooth, remove the
; card-mode tasks and this user's shortcuts, offer to delete the user's data.
Filename: "{app}\python\pythonw.exe"; Parameters: "-m leaudio.uninstall"; WorkingDir: "{app}"; \
  Flags: waituntilterminated; RunOnceId: "Cleanup"; Check: not UninstallSilent
Filename: "{app}\python\pythonw.exe"; Parameters: "-m leaudio.uninstall --silent"; WorkingDir: "{app}"; \
  Flags: waituntilterminated; RunOnceId: "CleanupSilent"; Check: UninstallSilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Tray: String;
  ResultCode: Integer;
begin
  Result := '';
  { An update: quit the running tray first (it holds the card and its files). }
  Tray := ExpandConstant('{app}\python\pythonw.exe');
  if FileExists(Tray) then
    ExecAsOriginalUser(Tray, '{#TrayParams} --quit', ExpandConstant('{app}'), SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
end;
