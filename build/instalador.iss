; Instalador do Universal Case Designer (Inno Setup 6.3+). Gerado por: python build/build.py instalador
;
;   Manual:      executar o Setup (assistente: para todos ou só para mim, pasta, atalhos)
;   Automático:  Setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- [/RELAUNCH=1] [/TAG=v1.2] [/KEEPPID=n]
;                (/SILENT em vez de /VERYSILENT mostra só a barra de progresso)

#ifndef AppVersion
  #error Informe /DAppVersion=x.y.z (use build/build.py)
#endif
#define AppName "Universal Case Designer"
#define AppExe "UniversalCaseDesigner.exe"
#define Origem "..\dist\UniversalCaseDesigner"

[Setup]
; NUNCA mude o AppId: é por ele que a atualização acha a instalação existente.
AppId={{8F3B2A61-5C1D-4E8B-9A57-2D6C0E4B7F19}
AppName={#AppName}
AppVersion={#AppVersion}
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableDirPage=no
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no
; Avisa o Explorer no fim da instalação para recarregar os ícones (o cache guarda o ícone antigo do .exe).
ChangesAssociations=yes
OutputDir=..\dist
OutputBaseFilename=UniversalCaseDesigner-Setup-{#AppVersion}-x64
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\assets\icons\updater.ico
UninstallDisplayIcon={app}\ucd.ico

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; Flags: unchecked

[Dirs]
; O programa grava em data\ ao lado do .exe: sem isto ele não funciona em Arquivos de Programas.
Name: "{app}\data"; Permissions: users-modify; Flags: uninsneveruninstall

[InstallDelete]
; Remove o programa antigo. data\ e os arquivos de configuração NUNCA entram aqui.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#Origem}\*"; DestDir: "{app}"; Excludes: "\data,\medidas_padrao.json,\reference_nodes.json,\server_config.json"; Flags: ignoreversion recursesubdirs createallsubdirs
; Ícone dos atalhos em arquivo próprio: não depende do ícone embutido no .exe nem do cache dele.
Source: "..\assets\icons\app.ico"; DestDir: "{app}"; DestName: "ucd.ico"; Flags: ignoreversion
Source: "..\medidas_padrao.json"; DestDir: "{app}"; Permissions: users-modify; Flags: onlyifdoesntexist uninsneveruninstall
Source: "..\reference_nodes.json"; DestDir: "{app}"; Permissions: users-modify; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\ucd.ico"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; IconFilename: "{app}\ucd.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "Abrir o {#AppName}"; Flags: postinstall nowait skipifsilent runasoriginaluser
Filename: "{app}\{#AppExe}"; Flags: nowait runasoriginaluser; Check: DeveReabrir

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#AppExe}"; Flags: runhidden; RunOnceId: "fechar"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""{#AppName} - Atualizacao"" /F"; Flags: runhidden; RunOnceId: "tarefa1"
Filename: "{sys}\schtasks.exe"; Parameters: "/Delete /TN ""{#AppName} - Rede P2P"" /F"; Flags: runhidden; RunOnceId: "tarefa2"

[Code]
function DeveReabrir: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

function Filtro: String;
var
  Manter: Integer;
begin
  Result := '/FI "IMAGENAME eq {#AppExe}"';
  Manter := StrToIntDef(ExpandConstant('{param:KEEPPID|0}'), 0);
  if Manter > 0 then
    Result := Result + ' /FI "PID ne ' + IntToStr(Manter) + '"';
end;

function EstaAberto: Boolean;
var
  Codigo: Integer;
begin
  Result := Exec(ExpandConstant('{cmd}'),
    '/C tasklist /NH /FO CSV ' + Filtro + ' | find /I "{#AppExe}"', '', SW_HIDE, ewWaitUntilTerminated, Codigo)
    and (Codigo = 0);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Codigo: Integer;
begin
  Result := '';
  if not EstaAberto then
    exit;
  if not WizardSilent then
    if MsgBox('O {#AppName} está aberto e será encerrado. Salve o seu trabalho antes de continuar.',
              mbConfirmation, MB_OKCANCEL) <> IDOK then
    begin
      Result := 'Instalação cancelada: feche o programa e tente de novo.';
      exit;
    end;
  { Sem /T de propósito: o instalador é filho do programa e morreria junto. }
  Exec(ExpandConstant('{sys}\taskkill.exe'), Filtro, '', SW_HIDE, ewWaitUntilTerminated, Codigo);
  Sleep(3000);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F ' + Filtro, '', SW_HIDE, ewWaitUntilTerminated, Codigo);
  Sleep(1000);
  if EstaAberto then
    Result := 'Não foi possível encerrar o programa. Feche-o e tente de novo.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Tag, Pasta: String;
begin
  Tag := ExpandConstant('{param:TAG|}');
  if (CurStep = ssPostInstall) and (Tag <> '') then
  begin
    Pasta := ExpandConstant('{app}\data\updates');
    ForceDirectories(Pasta);
    SaveStringToFile(Pasta + '\update_state.json', '{"installed_tag": "' + Tag + '"}', False);
  end;
end;
