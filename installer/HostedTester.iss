#ifndef BundleDir
  #error BundleDir is required
#endif
#ifndef ReleaseDir
  #error ReleaseDir is required
#endif
[Setup]
AppId={{0B29D8AF-486F-49A0-B416-A55C927A7292}
AppName=DND NCFU Tester
AppVersion=0.2.0
DefaultDirName={localappdata}\Programs\DND-NCFU-Tester
DefaultGroupName=DND NCFU Tester
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
OutputDir={#ReleaseDir}
OutputBaseFilename=DND-NCFU-Tester-Setup
SetupIconFile={#BundleDir}\_internal\rpg_vkr\ui\assets\DND-NCFU.ico
UninstallDisplayIcon={app}\DND-NCFU.exe
Compression=lzma2
SolidCompression=yes
[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\DND NCFU"; Filename: "{app}\DND-NCFU.exe"
