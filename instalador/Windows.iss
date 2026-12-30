#ifndef Versao
  #error Versao deve ser definida na compilacao
#endif
#ifndef Raiz
  #error Raiz deve ser definida na compilacao
#endif

[Setup]
AppId=Promed.RepassesClinica
AppName=Repasses da Clínica
AppVersion={#Versao}
AppPublisher=Promed Especialidades Médicas
DefaultDirName={localappdata}\Programs\RepassesClinica
DisableDirPage=yes
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
MinVersion=10.0
WizardStyle=modern
UninstallDisplayIcon={app}\RepassesClinica.exe
OutputDir={#Raiz}
OutputBaseFilename=Repasses-da-Clinica-Instalador
Compression=lzma2
SolidCompression=yes

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"

[Files]
Source: "{#Raiz}\dist\RepassesClinica\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Repasses da Clínica"; Filename: "{app}\RepassesClinica.exe"
Name: "{autodesktop}\Repasses da Clínica"; Filename: "{app}\RepassesClinica.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\RepassesClinica.exe"; Description: "Abrir Repasses da Clínica"; Flags: nowait postinstall skipifsilent
