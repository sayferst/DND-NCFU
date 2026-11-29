#ifndef ConsoleDir
  #error ConsoleDir is required
#endif
#ifndef ClientDir
  #error ClientDir is required
#endif
#ifndef ReleaseDir
  #error ReleaseDir is required
#endif
[Setup]
AppId={{A8A0494F-A858-4085-9A2A-7F0DB413692C}
AppName=DND NCFU Owner
AppVersion=0.2.0
DefaultDirName={localappdata}\Programs\DND-NCFU-Owner
DefaultGroupName=DND NCFU Owner
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
OutputDir={#ReleaseDir}
OutputBaseFilename=DND-NCFU-Owner-Setup
SetupIconFile={#ConsoleDir}\_internal\rpg_vkr\ui\assets\DND-NCFU.ico
UninstallDisplayIcon={app}\consoleDND\consoleDND.exe
Compression=lzma2
SolidCompression=yes
[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
[Files]
Source: "{#ConsoleDir}\*"; DestDir: "{app}\consoleDND"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#ClientDir}\*"; DestDir: "{app}\DND-NCFU"; Flags: ignoreversion recursesubdirs createallsubdirs
[Icons]
Name: "{group}\Панель consoleDND"; Filename: "{app}\consoleDND\consoleDND.exe"
Name: "{group}\Игра DND NCFU"; Filename: "{app}\DND-NCFU\DND-NCFU.exe"
