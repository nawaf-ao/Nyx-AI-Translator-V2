function Initialize-NyxInstallerDiagnostics {
  $LogDirectory = Join-Path $env:APPDATA "Nyx-AI-Translator\logs"
  try {
    New-Item -ItemType Directory -Path $LogDirectory -Force | Out-Null
    $script:NyxInstallerDiagnosticsPath = Join-Path $LogDirectory "nyx-installer-events.jsonl"
  } catch {
    $script:NyxInstallerDiagnosticsPath = $null
  }
}

function Write-NyxInstallerEvent {
  param(
    [Parameter(Mandatory = $true)][string]$Event,
    [Parameter(Mandatory = $true)][string]$Stage,
    [Parameter(Mandatory = $true)][string]$Status,
    [string]$SupportId = "",
    [hashtable]$Fields = @{}
  )
  if (-not $script:NyxInstallerDiagnosticsPath) { return }
  $SafeFields = [ordered]@{}
  foreach ($Key in @("operation", "state", "exit_code", "component_ready", "version")) {
    if ($Fields.ContainsKey($Key)) { $SafeFields[$Key] = $Fields[$Key] }
  }
  $Record = [ordered]@{
    schema_version = 1
    timestamp = [DateTime]::UtcNow.ToString("o")
    level = if ($Status -eq "failed") { "error" } else { "info" }
    component = "windows-installer"
    event = $Event
    stage = $Stage
    status = $Status
    fields = $SafeFields
  }
  if ($SupportId) { $Record.support_id = $SupportId }
  try {
    Add-Content -LiteralPath $script:NyxInstallerDiagnosticsPath `
      -Value ($Record | ConvertTo-Json -Compress -Depth 4) `
      -Encoding UTF8
  } catch {
    # Diagnostics must never block installation.
  }
}

function Test-NyxNativeCommand {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string[]]$Arguments
  )

  # Windows PowerShell can promote a native program's stderr to NativeCommandError
  # when the caller uses ErrorActionPreference=Stop. Missing py.exe runtimes are a
  # normal probe result, so suppress only this probe while preserving strict error
  # handling for the installer itself.
  $PreviousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    $null = & $FilePath @Arguments 2>$null
    $ExitCode = $LASTEXITCODE
    return $ExitCode -eq 0
  } catch {
    return $false
  } finally {
    $ErrorActionPreference = $PreviousErrorActionPreference
  }
}

function Test-NyxPythonCommand {
  param(
    [Parameter(Mandatory = $true)][string]$FilePath,
    [Parameter(Mandatory = $true)][string[]]$Arguments
  )
  return Test-NyxNativeCommand -FilePath $FilePath -Arguments $Arguments
}

function Update-NyxProcessPath {
  $MachinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
  $UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
  $env:Path = (@($MachinePath, $UserPath, $env:Path) | Where-Object { $_ }) -join ";"
}

function Get-NyxPackageVersion {
  param([Parameter(Mandatory = $true)][string]$SourceDirectory)
  # Startup can precede Python installation. Read only the [project] section.
  $InProject = $false
  foreach ($Line in (Get-Content -LiteralPath (Join-Path $SourceDirectory 'pyproject.toml'))) {
    if ($Line -match '^\s*\[') { $InProject = $Line -match '^\s*\[project\]\s*(?:#.*)?$' }
    if ($InProject -and $Line -match '^\s*version\s*=\s*["'']([^"'']+)["'']') { return $Matches[1] }
  }
  return 'unknown'
}

function Invoke-NyxDownloadFile {
  param(
    [Parameter(Mandatory = $true)][string]$Uri,
    [Parameter(Mandatory = $true)][string]$Destination,
    [Parameter(Mandatory = $true)][string]$ExpectedSha256,
    [Parameter(Mandatory = $true)][string]$DisplayName
  )

  $Parent = Split-Path -Parent $Destination
  New-Item -ItemType Directory -Path $Parent -Force | Out-Null
  if (Test-Path -LiteralPath $Destination) {
    $ExistingSha256 = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
    if ($ExistingSha256 -eq $ExpectedSha256) {
      Write-Host "Using previously verified $DisplayName download."
      return
    }
    Remove-Item -LiteralPath $Destination -Force
  }
  Write-Host "Downloading $DisplayName..."
  $Curl = Get-Command curl.exe -ErrorAction SilentlyContinue
  if ($Curl) {
    $PreviousErrorActionPreference = $ErrorActionPreference
    try {
      $ErrorActionPreference = "Continue"
      # Retry transient errors, not permanent HTTP errors such as 403 or 404.
      & $Curl.Source -L --fail --retry 8 --retry-connrefused --retry-delay 2 `
        --connect-timeout 30 `
        --ssl-revoke-best-effort `
        --output $Destination $Uri
      $DownloadExitCode = $LASTEXITCODE
    } finally {
      $ErrorActionPreference = $PreviousErrorActionPreference
    }
    if ($DownloadExitCode -ne 0) {
      throw "Downloading $DisplayName failed with curl exit code $DownloadExitCode."
    }
  } else {
    $PreviousProgressPreference = $ProgressPreference
    try {
      $ProgressPreference = "Continue"
      [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
      Invoke-WebRequest -Uri $Uri -OutFile $Destination -UseBasicParsing
    } finally {
      $ProgressPreference = $PreviousProgressPreference
    }
  }

  $ActualSha256 = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
  if ($ActualSha256 -ne $ExpectedSha256) {
    Remove-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
    throw "$DisplayName failed SHA-256 verification."
  }
}

function Install-NyxPython312 {
  param([Parameter(Mandatory = $true)][string]$DownloadDirectory)

  $IsArm64 = (
    $env:PROCESSOR_ARCHITECTURE -eq "ARM64" -or
    ${env:PROCESSOR_ARCHITEW6432} -eq "ARM64"
  )
  if ($IsArm64) {
    $InstallerName = "python-3.12.10-arm64.exe"
    $InstallerUri = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-arm64.exe"
    $InstallerSha256 = "377AC8FD478987940088E879441E702A71B53164D2A1E6F1D51FF77A7E470258"
    $InstallerDisplayName = "Python 3.12.10 (official ARM64 installer)"
  } else {
    $InstallerName = "python-3.12.10-amd64.exe"
    $InstallerUri = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
    $InstallerSha256 = "67B5635E80EA51072B87941312D00EC8927C4DB9BA18938F7AD2D27B328B95FB"
    $InstallerDisplayName = "Python 3.12.10 (official x64 installer)"
  }

  $Installer = Join-Path $DownloadDirectory $InstallerName
  Invoke-NyxDownloadFile `
    -Uri $InstallerUri `
    -Destination $Installer `
    -ExpectedSha256 $InstallerSha256 `
    -DisplayName $InstallerDisplayName

  Write-Host "Installing Python 3.12 for the current Windows user..."
  $InstallArguments = @(
    "/quiet",
    "InstallAllUsers=0",
    # Nyx invokes this interpreter by its verified absolute path and builds its
    # own virtual environment. Keep the base runtime private to the current
    # user instead of changing the user's PATH or file associations.
    "PrependPath=0",
    "AssociateFiles=0",
    "Include_pip=1",
    # Nyx launches the discovered interpreter directly. Avoiding the separate
    # Python Launcher MSI keeps the per-user install non-admin and prevents a
    # launcher transaction from blocking unattended/fresh-machine setup.
    "Include_launcher=0",
    "Include_doc=0",
    "Include_dev=0",
    "Include_tcltk=0",
    "Include_tools=0",
    "Include_test=0",
    "Shortcuts=0"
  )
  $InstallerLog = Join-Path $DownloadDirectory "python-3.12.10-install.log"
  $InstallArguments += @("/log", $InstallerLog)
  $Process = Start-Process `
    -FilePath $Installer `
    -ArgumentList $InstallArguments `
    -PassThru
  if (-not $Process.WaitForExit(1200000)) {
    Stop-Process -Id $Process.Id -Force -ErrorAction SilentlyContinue
    throw "The official Python installer timed out after 20 minutes. Log: $InstallerLog"
  }
  if ($Process.ExitCode -ne 0) {
    throw "The official Python installer failed with exit code $($Process.ExitCode)."
  }
  $ExpectedPython = Join-Path (
    $env:LOCALAPPDATA
  ) "Programs\Python\Python312\python.exe"
  if (-not (Test-Path -LiteralPath $ExpectedPython -PathType Leaf)) {
    Write-Host (
      "Python registration exists without a usable runtime; " +
      "running the official repair mode..."
    )
    $RepairProcess = Start-Process `
      -FilePath $Installer `
      -ArgumentList (@("/repair") + $InstallArguments) `
      -PassThru
    if (-not $RepairProcess.WaitForExit(1200000)) {
      Stop-Process -Id $RepairProcess.Id -Force -ErrorAction SilentlyContinue
      throw "The official Python repair timed out after 20 minutes. Log: $InstallerLog"
    }
    if ($RepairProcess.ExitCode -ne 0) {
      throw (
        "The official Python repair failed with exit code " +
        "$($RepairProcess.ExitCode)."
      )
    }
  }
  Update-NyxProcessPath
}

function Install-NyxPortableTool {
  param(
    [Parameter(Mandatory = $true)][string]$Uri,
    [Parameter(Mandatory = $true)][string]$ExpectedSha256,
    [Parameter(Mandatory = $true)][string]$DisplayName,
    [Parameter(Mandatory = $true)][string]$ExecutableName,
    [Parameter(Mandatory = $true)][string]$DestinationDirectory,
    [Parameter(Mandatory = $true)][string]$DownloadDirectory
  )

  $ArchiveName = ([IO.Path]::GetFileNameWithoutExtension($ExecutableName)) + ".zip"
  $Archive = Join-Path $DownloadDirectory $ArchiveName
  $Extracted = Join-Path $DownloadDirectory ([IO.Path]::GetRandomFileName())
  try {
    Invoke-NyxDownloadFile -Uri $Uri -Destination $Archive -ExpectedSha256 $ExpectedSha256 -DisplayName $DisplayName
    Write-Host "Installing $DisplayName inside SubNyx..."
    Expand-Archive -LiteralPath $Archive -DestinationPath $Extracted -Force
    $Executable = Get-ChildItem -LiteralPath $Extracted -Filter $ExecutableName -File -Recurse |
      Select-Object -First 1
    if (-not $Executable) {
      throw "$DisplayName archive did not contain $ExecutableName."
    }
    if (Test-Path -LiteralPath $DestinationDirectory) {
      Remove-Item -LiteralPath $DestinationDirectory -Recurse -Force
    }
    New-Item -ItemType Directory -Path $DestinationDirectory -Force | Out-Null
    Copy-Item -Path (Join-Path $Executable.Directory.FullName "*") `
      -Destination $DestinationDirectory -Recurse -Force
  } finally {
    Remove-Item -LiteralPath $Extracted -Recurse -Force -ErrorAction SilentlyContinue
  }
}

function Get-NyxSupportedPython {
  $Probe = "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)"
  # Check the official per-user install locations directly before relying on
  # PATH, launcher registration, or wildcard enumeration. Windows may not
  # refresh those discovery mechanisms immediately after a quiet install.
  foreach ($Candidate in @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe")
  )) {
    if (
      (Test-Path -LiteralPath $Candidate -PathType Leaf) -and
      (Test-NyxPythonCommand -FilePath $Candidate -Arguments @("-c", $Probe))
    ) {
      return [pscustomobject]@{ Path = $Candidate; Selector = $null }
    }
  }
  $Launcher = Get-Command py.exe -ErrorAction SilentlyContinue
  if ($Launcher) {
    foreach ($Version in @("3.12", "3.11", "3.13")) {
      if (Test-NyxPythonCommand -FilePath $Launcher.Source -Arguments @("-$Version", "-c", $Probe)) {
        return [pscustomobject]@{ Path = $Launcher.Source; Selector = "-$Version" }
      }
    }
  }

  $Candidates = New-Object System.Collections.Generic.List[string]
  $Direct = Get-Command python.exe -ErrorAction SilentlyContinue
  if ($Direct) { $Candidates.Add($Direct.Source) }
  foreach ($Root in @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python"),
    $env:ProgramFiles,
    ${env:ProgramFiles(x86)}
  )) {
    if (-not $Root -or -not (Test-Path -LiteralPath $Root)) { continue }
    Get-ChildItem -Path (Join-Path $Root "Python3*\python.exe") -File -ErrorAction SilentlyContinue |
      ForEach-Object { $Candidates.Add($_.FullName) }
  }
  foreach ($Candidate in ($Candidates | Select-Object -Unique)) {
    if (Test-NyxPythonCommand -FilePath $Candidate -Arguments @("-c", $Probe)) {
      return [pscustomobject]@{ Path = $Candidate; Selector = $null }
    }
  }
  return $null
}

function Test-NyxWingetNoActionExitCode {
  param([Parameter(Mandatory = $true)][int64]$ExitCode)

  # Winget reports "already installed/no applicable upgrade" as HRESULT
  # 0x8A15002B. PowerShell exposes native HRESULTs as signed Int32 values.
  $UnsignedExitCode = [BitConverter]::ToUInt32(
    [BitConverter]::GetBytes([int32]$ExitCode),
    0
  )
  return $UnsignedExitCode -eq [Convert]::ToUInt32("8A15002B", 16)
}

function Ensure-NyxWingetPackage {
  param(
    [Parameter(Mandatory = $true)][string]$WingetPath,
    [Parameter(Mandatory = $true)][string]$PackageId,
    [Parameter(Mandatory = $true)][string]$DisplayName
  )

  $PreviousErrorActionPreference = $ErrorActionPreference
  try {
    $ErrorActionPreference = "Continue"
    $Architecture = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
    & $WingetPath install --id $PackageId -e `
      --source winget `
      --architecture $Architecture `
      --silent `
      --disable-interactivity `
      --accept-package-agreements `
      --accept-source-agreements
    $ExitCode = $LASTEXITCODE
  } catch {
    $ExitCode = if ($LASTEXITCODE) { $LASTEXITCODE } else { 1 }
  } finally {
    $ErrorActionPreference = $PreviousErrorActionPreference
  }

  if ($ExitCode -eq 0) {
    Update-NyxProcessPath
    return
  }
  if (Test-NyxWingetNoActionExitCode -ExitCode $ExitCode) {
    Write-Host "$DisplayName is already installed; no upgrade was needed."
    Update-NyxProcessPath
    return
  }
  throw "Winget could not install $DisplayName ($PackageId); exit code $ExitCode."
}

function Select-NyxRuntimeProcesses {
  param([string]$InstallRoot, [array]$Processes, [array]$ProcessTree)
  $Scripts = Join-Path $InstallRoot "runtime\Scripts"
  $Targets = @(
    "nyx-translator.exe", "nyx-translator-gui.exe", "nyx-translator-mcp.exe",
    "subnyx.exe", "subnyx-gui.exe", "subnyx-mcp.exe", "python.exe", "pythonw.exe"
  ) | ForEach-Object { Join-Path $Scripts $_ }
  # Only the portable media executables installed in this private copy.
  $Targets += @("ffmpeg\ffmpeg.exe", "ffmpeg\ffprobe.exe", "mkvtoolnix\mkvextract.exe",
                "mkvtoolnix\mkvmerge.exe") | ForEach-Object { Join-Path $InstallRoot "tools\$_" }
  $Redirectors = @{}
  foreach ($Process in $Processes) {
    if ($Process.Path -and $Targets -contains $Process.Path) {
      if ($Process.ProcessName -in @("python", "pythonw")) {
        $Redirectors[[int]$Process.Id] = $Process
      }
      $Process
    }
  }
  # A private venv redirector starts a Python child outside the runtime.
  # Require its verified parent. A path in a command line proves no ownership.
  foreach ($Child in $ProcessTree) {
    $Parent = $Redirectors[[int]$Child.ParentProcessId]
    if (-not $Parent -or $Child.Name -notin @("python.exe", "pythonw.exe")) { continue }
    foreach ($Process in $Processes) {
      if ($Process.Id -eq $Child.ProcessId -and $Process.Path -and
          $Process.Path -ieq $Child.ExecutablePath -and $Process.Path -notin $Targets -and
          $Process.StartTime -and $Parent.StartTime -and $Process.StartTime -ge $Parent.StartTime) {
        $Process
      }
    }
  }
}

function Stop-NyxInstalledProcesses {
  param([string]$InstallRoot)
  if (-not (Test-Path -LiteralPath $InstallRoot)) { return }
  $Candidates = @(Get-Process -Name "nyx-translator*", "subnyx*", "python", "pythonw", "ffmpeg", "ffprobe", "mkvmerge", "mkvextract" -ErrorAction SilentlyContinue)
  if (-not $Candidates) { return }
  $Tree = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue)
  $Processes = @(Select-NyxRuntimeProcesses $InstallRoot $Candidates $Tree)
  if (-not $Processes) { return }
  Write-Host "Closing $(@($Processes).Count) running SubNyx process(es) before changing the installation..."
  foreach ($Process in $Processes) {
    Stop-Process -InputObject $Process -Force -ErrorAction SilentlyContinue
  }
  foreach ($Attempt in 1..20) {
    Start-Sleep -Milliseconds 250
    if (-not ($Processes | Where-Object { -not $_.HasExited })) { return }
  }
  throw "SubNyx is still running and its isolated runtime is locked. Close SubNyx and retry."
}

function Assert-NyxAliasAvailability {
  param([string]$Venv)
  # The installer adds nothing to PATH. Refuse ambiguous commands and never
  # let pip overwrite an unrecognized executable in our private Scripts folder.
  $Site = Join-Path $Venv "Lib\site-packages"
  foreach ($Name in @("subnyx", "subnyx-gui", "subnyx-mcp")) {
    $Target = Join-Path $Venv "Scripts\$Name.exe"
    $Commands = Get-Command $Name -CommandType Application,ExternalScript -All -ErrorAction SilentlyContinue
    foreach ($Command in $Commands) {
      if ($Command.Path -ine $Target) {
        throw "Another $Name command is on PATH. Resolve the conflict before installing SubNyx."
      }
    }
    if (-not (Test-Path -LiteralPath $Target)) { continue }
    $Item = Get-Item -LiteralPath $Target -Force
    $Owned = $false
    if (-not ($Item.PSIsContainer -or $Item.LinkType -or ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) -and
        (Test-Path -LiteralPath $Site -PathType Container)) {
      $Hash = [Security.Cryptography.SHA256]::Create()
      try {
        $Digest = [Convert]::ToBase64String($Hash.ComputeHash([IO.File]::ReadAllBytes($Target)))
        $Expected = "sha256=" + $Digest.TrimEnd('=').Replace('+', '-').Replace('/', '_')
      } finally {
        $Hash.Dispose()
      }
      foreach ($Package in (Get-ChildItem -LiteralPath $Site -Directory -Filter "nyx_ai_translator-*.dist-info")) {
        $Record = Join-Path $Package.FullName "RECORD"
        if (-not (Test-Path -LiteralPath $Record -PathType Leaf)) { continue }
        $Rows = Import-Csv -LiteralPath $Record -Header File,Digest,Size -Encoding UTF8
        foreach ($Row in $Rows) {
          if ($Row.File.Replace('\', '/') -ieq "../../Scripts/$Name.exe" -and $Row.Digest -ceq $Expected) {
            $Owned = $true
          }
        }
      }
    }
    if (-not $Owned) { throw "Cannot verify ownership of $Name.exe in the isolated runtime." }
  }
}

function New-NyxShortcutShell {
  # Windows PowerShell's WScript.Shell rejects target paths outside the ANSI
  # code page. Use the Unicode shell-link interface for both reads and writes.
  if (-not ('SubNyx.Shortcuts' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

namespace SubNyx {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class ShellLink {}

    [ComImport, Guid("000214F9-0000-0000-C000-000000000046"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int size, IntPtr data, uint flags);
        // Reserved slots keep the native method order. Never call them.
        void GetIDList(); void SetIDList();
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int size);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int size);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder text, int size);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetHotkey(); void SetHotkey(); void GetShowCmd(); void SetShowCmd();
        void GetIconLocation(); void SetIconLocation(); void SetRelativePath(); void Resolve();
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string path);
    }

    public class Shortcuts {
        public Shortcut CreateShortcut(string path) { return new Shortcut(path); }
    }

    public class Shortcut {
        readonly string file;
        public string TargetPath { get; set; }
        public string Description { get; set; }
        public string WorkingDirectory { get; set; }
        public string Arguments { get; set; }

        internal Shortcut(string path) {
            file = path;
            if (!File.Exists(file)) return;
            var link = (IShellLinkW)new ShellLink();
            try {
                ((IPersistFile)link).Load(file, 0);
                var text = new StringBuilder(32768);
                link.GetPath(text, text.Capacity, IntPtr.Zero, 4); // SLGP_RAWPATH, no resolution
                TargetPath = text.ToString();
                link.GetDescription(text.Clear(), text.Capacity);
                Description = text.ToString();
                link.GetWorkingDirectory(text.Clear(), text.Capacity);
                WorkingDirectory = text.ToString();
                link.GetArguments(text.Clear(), text.Capacity);
                Arguments = text.ToString();
            } finally { Marshal.ReleaseComObject(link); }
        }

        public void Save() {
            var link = (IShellLinkW)new ShellLink();
            try {
                link.SetPath(TargetPath);
                link.SetWorkingDirectory(WorkingDirectory);
                link.SetDescription(Description);
                if (!String.IsNullOrEmpty(Arguments)) link.SetArguments(Arguments);
                ((IPersistFile)link).Save(file, true);
            } finally { Marshal.ReleaseComObject(link); }
        }
    }
}
'@
  }
  return [SubNyx.Shortcuts]::new()
}

function Test-NyxShortcut {
  param($Shell, [string]$Path, [string]$InstallRoot)
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
  $Item = Get-Item -LiteralPath $Path -Force
  if ($Item.LinkType -or ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
  # Do not mistake a locked or inaccessible link for an unowned one and
  # accidentally leave a duplicate on upgrade or an orphan on uninstall.
  $Probe = [IO.File]::Open($Path, 'Open', 'Read', 'None')
  $Probe.Dispose()
  try {
    $Link = $Shell.CreateShortcut($Path)
    $Name = [IO.Path]::GetFileNameWithoutExtension($Path)
    return (
      $Name -in @("SubNyx", "Nyx AI Translator") -and
      $Link.Description -ceq "$Name local web interface" -and
      $Link.TargetPath -ieq (Join-Path $InstallRoot "runtime\Scripts\nyx-translator-gui.exe") -and
      $Link.WorkingDirectory -ieq $InstallRoot -and
      -not $Link.Arguments
    )
  } catch {
    return $false
  }
}

function Update-NyxShortcut {
  param($Shell, [string]$Folder, [string]$InstallRoot, [switch]$Create, [switch]$Uninstall, [switch]$CheckOnly)
  if (-not $Folder) { return }
  $Current = Join-Path $Folder "SubNyx.lnk"
  $Legacy = Join-Path $Folder "Nyx AI Translator.lnk"
  if ($Uninstall) {
    foreach ($Path in @($Current, $Legacy)) {
      if ((Test-NyxShortcut $Shell $Path $InstallRoot) -and -not $CheckOnly) {
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
      }
    }
    return
  }
  # A repair without -DesktopShortcut must still migrate a prior desktop link.
  $Created = $false
  $Migrate = Test-NyxShortcut $Shell $Legacy $InstallRoot
  if (-not ($Create -or $Migrate)) { return }
  if (Test-Path -LiteralPath $Current) {
    if (-not (Test-NyxShortcut $Shell $Current $InstallRoot)) {
      throw "An unrelated SubNyx.lnk already exists in $Folder. No shortcut was replaced."
    }
  } elseif (-not $CheckOnly) {
    [void][IO.Directory]::CreateDirectory($Folder)
    # Publish without replacement even if another shortcut appeared during setup.
    $Temp = Join-Path $Folder ([Guid]::NewGuid().ToString("N") + ".lnk")
    try {
      $Link = $Shell.CreateShortcut($Temp)
      $Link.TargetPath = Join-Path $InstallRoot "runtime\Scripts\nyx-translator-gui.exe"
      $Link.WorkingDirectory = $InstallRoot
      $Link.Description = "SubNyx local web interface"
      $Link.Save()
      [IO.File]::Move($Temp, $Current)
      $Created = $true
    } finally {
      if (Test-Path -LiteralPath $Temp) { Remove-Item -LiteralPath $Temp -Force }
    }
  }
  if (-not $CheckOnly -and $Migrate) {
    try {
      if (Test-NyxShortcut $Shell $Legacy $InstallRoot) {
        Remove-Item -LiteralPath $Legacy -Force -ErrorAction Stop
      }
    } catch {
      # A reader may have locked the old link after preflight. Undo only
      # the link this invocation published, after checking ownership again.
      if ($Created -and (Test-NyxShortcut $Shell $Current $InstallRoot)) {
        Remove-Item -LiteralPath $Current -Force -ErrorAction Stop
      }
      throw
    }
  }
}
