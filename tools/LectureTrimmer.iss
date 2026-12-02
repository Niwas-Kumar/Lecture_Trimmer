; Inno Setup script for the Lecture Trimmer desktop installer.
; Compiled by tools/build_desktop.py (--package-only) with:
;   ISCC /DVersion=1.2.0 /DDistDir=<dist\LectureTrimmer> /DOutputDir=<releases\1.2.0> tools\LectureTrimmer.iss
; Installs per user (no administrator rights) into the folder the app has always used, so
; saved lectures, settings and the update state in %LOCALAPPDATA%\LectureTrimmer are untouched.

#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef DistDir
  #define DistDir "..\dist\LectureTrimmer"
#endif
#ifndef OutputDir
  #define OutputDir "..\releases\" + Version
#endif

[Setup]
AppId={{7D1C0C3E-5B1F-4C8E-9B5A-2F4E6A8D1C20}
AppName=Lecture Trimmer
AppVersion={#Version}
AppVerName=Lecture Trimmer {#Version}
AppPublisher=Lecture Trimmer
DefaultDirName={localappdata}\Programs\LectureTrimmer
DisableDirPage=yes
DefaultGroupName=Lecture Trimmer
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir={#OutputDir}
OutputBaseFilename=LectureTrimmer-{#Version}-Setup
SetupIconFile=..\assets\lecture-trimmer.ico
UninstallDisplayIcon={app}\LectureTrimmer.exe
UninstallDisplayName=Lecture Trimmer
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
VersionInfoVersion={#Version}
VersionInfoDescription=Lecture Trimmer setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
; Shown on the welcome page.
WelcomeLabel2=This will install Lecture Trimmer {#Version} for your Windows account.%n%nPython and FFmpeg are included. No administrator access is needed. Your saved lectures are kept when upgrading.

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"

[InstallDelete]
; A clean program folder: files of the previous version that no longer exist are not left behind,
; and the backup folders made by the earlier installer are removed. Data lives elsewhere.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{localappdata}\Programs\LectureTrimmer-backup-*"
Type: filesandordirs; Name: "{localappdata}\Programs\LectureTrimmer-installing"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Lecture Trimmer"; Filename: "{app}\LectureTrimmer.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Lecture Trimmer"; Filename: "{app}\LectureTrimmer.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\LectureTrimmer.exe"; Description: "Open Lecture Trimmer"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
// Uninstall removes the program only; lectures and settings stay in %LOCALAPPDATA%\LectureTrimmer.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    MsgBox('Lecture Trimmer was removed. Your saved lectures and settings in ' +
           ExpandConstant('{localappdata}\LectureTrimmer') + ' were kept; delete that folder if you no longer need them.',
           mbInformation, MB_OK);
end;
