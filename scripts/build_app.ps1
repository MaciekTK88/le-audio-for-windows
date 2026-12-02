# Builds LE Audio for Windows for people who are not developers (docs/INSTALL.md):
#
#   build\app\LE Audio for Windows\                   the app folder: Python (python.org's
#                                                     embeddable build) + Tcl/Tk + packages
#   build\installer\LE-Audio-for-Windows-<v>-setup.exe  Inno Setup installer of that folder
#
# Needs the developer environment first (scripts\setup.ps1: .venv, third_party\bumble and
# third_party\liblc3 at the pinned commits, MinGW gcc for liblc3). No admin rights; does
# not touch the Bluetooth card. Downloads (pinned, SHA-256 checked, in build\cache):
# Python's embeddable zip and tcltk.msi from python.org, the wheels in
# packaging\constraints.txt from PyPI (hashes there, into build\wheels\pypi), Inno Setup
# (portable, into third_party\innosetup).
#
#   powershell -ExecutionPolicy Bypass -File scripts\build_app.ps1 [-NoInstaller]

param([switch]$NoInstaller)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'  # Invoke-WebRequest is very slow with the progress bar
. (Join-Path $PSScriptRoot 'pins.ps1')

$Root = Split-Path -Parent $PSScriptRoot
$Build = Join-Path $Root 'build'
$Cache = Join-Path $Build 'cache'
$Wheels = Join-Path $Build 'wheels'
$AppDir = Join-Path $Build 'app\LE Audio for Windows'
$Runtime = Join-Path $AppDir 'python'
$Site = Join-Path $Runtime 'Lib\site-packages'
$VenvPython = Join-Path $Root '.venv\Scripts\python.exe'
$Constraints = Join-Path $Root 'packaging\constraints.txt'
$InnoDir = Join-Path $Root 'third_party\innosetup'

function Step([string]$Text) { Write-Host "==> $Text" -ForegroundColor Cyan }

function Invoke-Native([string]$What, [scriptblock]$Command, [switch]$Show) {
    # Windows PowerShell turns a native program's stderr into errors, which
    # 'Stop' would make fatal (pip and setuptools print warnings there).
    # Prints the output only with -Show or when the program fails.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = & $Command 2>&1 } finally { $ErrorActionPreference = $saved }
    if ($LASTEXITCODE -ne 0 -or $Show) { $output | ForEach-Object { Write-Host "    $_" } }
    if ($LASTEXITCODE -ne 0) { throw "$What failed (exit code $LASTEXITCODE)" }
}

function Get-Pinned([string]$Url, [string]$Sha256) {
    New-Item -ItemType Directory -Force $Cache | Out-Null
    $file = Join-Path $Cache ([IO.Path]::GetFileName($Url))
    if (-not (Test-Path $file)) {
        Write-Host "    downloading $Url"
        Invoke-WebRequest -Uri $Url -OutFile "$file.part" -UseBasicParsing
        Move-Item -Force "$file.part" $file
    }
    $actual = (Get-FileHash $file -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $Sha256) {
        Remove-Item $file
        throw "SHA-256 mismatch for $Url`n  expected $Sha256`n  got      $actual"
    }
    return $file
}

function Assert-Signed([string]$File, [string]$Signer) {
    $sig = Get-AuthenticodeSignature $File
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notlike "CN=$Signer,*") {
        throw "${File}: signature $($sig.Status), signer $($sig.SignerCertificate.Subject)"
    }
}

function Assert-Commit([string]$Dir, [string]$Commit) {
    $head = (git -C $Dir rev-parse HEAD).Trim()
    if ($head -ne $Commit) { throw "$Dir is at $head, not the pinned $Commit (run scripts\setup.ps1)" }
    if (git -C $Dir status --porcelain --untracked-files=no) { throw "$Dir has local changes" }
}

# --- 0. Inputs ---------------------------------------------------------------------
Step 'Checking the developer environment'
if (-not (Test-Path $VenvPython)) { throw '.venv missing: run scripts\setup.ps1 first' }
$venvVersion = (& $VenvPython -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
$wantVersion = ($PythonVersion -split '\.')[0..1] -join '.'
if ($venvVersion -ne $wantVersion) {
    throw ".venv runs Python $venvVersion, the app bundles ${PythonVersion}; the wheels would not match"
}
Assert-Commit (Join-Path $Root 'third_party\bumble') $BumbleCommit
Assert-Commit (Join-Path $Root 'third_party\liblc3') $Lc3Commit
$AppVersion = (& $VenvPython -c "import tomllib; print(tomllib.load(open(r'$Root\pyproject.toml', 'rb'))['project']['version'])").Trim()
$GitCommit = (git -C $Root rev-parse --short HEAD).Trim()
if (git -C $Root status --porcelain --untracked-files=no) { $GitCommit += '+changes' }
Write-Host "    version $AppVersion ($GitCommit), Python $PythonVersion"

# --- 1. Wheels we build ourselves -------------------------------------------------------
Step 'Building wheels: Bumble, lc3py (liblc3 with gcc), le-audio-for-windows'
$Local = Join-Path $Wheels 'local'
if (Test-Path $Local) { Remove-Item -Recurse -Force $Local }
New-Item -ItemType Directory -Force $Local | Out-Null
Invoke-Native 'pip wheel Bumble' { & $VenvPython -m pip wheel --quiet --no-deps --wheel-dir $Local (Join-Path $Root 'third_party\bumble') }
# liblc3 needs a C compiler, so its wheel is kept per commit.
$Lc3Wheels = Join-Path $Wheels "lc3py-$Lc3Commit"
if (-not (Get-ChildItem $Lc3Wheels -Filter 'lc3py-*.whl' -ErrorAction SilentlyContinue)) {
    if (-not (Get-Command gcc -ErrorAction SilentlyContinue)) { throw 'gcc (MinGW-w64) is not on PATH; it builds liblc3' }
    $env:CC = 'gcc'
    Invoke-Native 'pip wheel lc3py' { & $VenvPython -m pip wheel --quiet --no-deps --wheel-dir $Lc3Wheels (Join-Path $Root 'third_party\liblc3') }
}
Copy-Item (Get-ChildItem $Lc3Wheels -Filter 'lc3py-*.whl').FullName $Local
Invoke-Native 'pip wheel le-audio-for-windows' { & $VenvPython -m pip wheel --quiet --no-deps --wheel-dir $Local $Root }

# --- 2. Python runtime ------------------------------------------------------------------
Step "Python $PythonVersion (embeddable) and Tcl/Tk"
if (Test-Path (Join-Path $Build 'app')) { Remove-Item -Recurse -Force (Join-Path $Build 'app') }
New-Item -ItemType Directory -Force $Runtime | Out-Null
Expand-Archive (Get-Pinned $PythonEmbedUrl $PythonEmbedSha256) -DestinationPath $Runtime
foreach ($exe in 'python.exe', 'pythonw.exe') { Assert-Signed (Join-Path $Runtime $exe) 'Python Software Foundation' }
# Only these paths, no `import site`: in this mode Python ignores PYTHONPATH and
# the registry, but `import site` would add the user's own site-packages
# (%APPDATA%\Python), which the elevated card-mode tasks must not load.
$pth = Get-ChildItem $Runtime -Filter 'python*._pth' | Select-Object -First 1
$zipName = [IO.Path]::GetFileNameWithoutExtension($pth.Name) + '.zip'
Set-Content -Encoding ascii $pth.FullName "$zipName`r`n.`r`nLib`r`nLib\site-packages`r`n"
# tkinter: administrative install (extracts files, no admin needed) of python.org's tcltk.msi.
$TclTk = Join-Path $Build 'tcltk'
if (Test-Path $TclTk) { Remove-Item -Recurse -Force $TclTk }
$msi = Get-Pinned $PythonTclTkUrl $PythonTclTkSha256
Assert-Signed $msi 'Python Software Foundation'
$p = Start-Process msiexec.exe -ArgumentList @('/a', "`"$msi`"", '/qn', "TARGETDIR=`"$TclTk`"") -Wait -PassThru
if ($p.ExitCode -ne 0) { throw "msiexec /a tcltk.msi failed ($($p.ExitCode))" }
Copy-Item (Join-Path $TclTk 'DLLs\*') $Runtime  # _tkinter.pyd, tcl86t.dll, tk86t.dll, zlib1.dll
New-Item -ItemType Directory -Force (Join-Path $Runtime 'Lib'), (Join-Path $Runtime 'tcl') | Out-Null
Copy-Item -Recurse (Join-Path $TclTk 'Lib\tkinter') (Join-Path $Runtime 'Lib\tkinter')
foreach ($dir in Get-ChildItem (Join-Path $TclTk 'tcl') -Directory) {  # tcl8, tcl8.6, tk8.6, dde, reg
    Copy-Item -Recurse $dir.FullName (Join-Path $Runtime "tcl\$($dir.Name)")
}
Remove-Item -Recurse -Force (Join-Path $Runtime 'tcl\nmake') -ErrorAction SilentlyContinue

# --- 3. Packages ------------------------------------------------------------------------
Step 'Downloading the pinned wheels (SHA-256 checked), installing into python\Lib\site-packages'
# Hash-checking mode: each file must match its --hash in constraints.txt (the
# Windows wheel scripts\pin_hashes.py recorded), or the download fails.
$Pypi = Join-Path $Wheels 'pypi'
if (Test-Path $Pypi) { Remove-Item -Recurse -Force $Pypi }
Invoke-Native 'pip download --require-hashes' {
    & $VenvPython -m pip download --quiet --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: `
        --dest $Pypi --requirement $Constraints
}
# Offline, from those files and our own wheels only: a dependency missing from
# constraints.txt fails here instead of coming from PyPI unchecked. (Hashes in a
# --constraint file would demand hashes for our own wheels too, which are not
# reproducible.)
$localWheels = (Get-ChildItem $Local -Filter '*.whl').FullName
Invoke-Native 'pip install --target' {
    & $VenvPython -m pip install --quiet --disable-pip-version-check --no-compile --only-binary=:all: `
        --no-index --find-links $Pypi --find-links $Local --target $Site @localWheels
}
Remove-Item -Recurse -Force (Join-Path $Site 'bin') -ErrorAction SilentlyContinue  # launchers for .venv's Python
# Every installed distribution must be pinned (or one we built), and every pin installed.
$pinned = @{}
foreach ($line in Get-Content $Constraints) {
    if ($line -match '^([A-Za-z0-9_.\-]+)==') { $pinned[($Matches[1] -replace '[-_.]+', '-').ToLower()] = $true }
}
foreach ($name in 'bumble', 'lc3py', 'le-audio-for-windows') { $pinned[$name] = $true }
$installed = @{}
$unpinned = @()
foreach ($dist in Get-ChildItem $Site -Directory -Filter '*.dist-info') {
    $name = (($dist.Name -replace '-[^-]+\.dist-info$', '') -replace '[-_.]+', '-').ToLower()
    $installed[$name] = $true
    if (-not $pinned.ContainsKey($name)) { $unpinned += $dist.Name }
}
if ($unpinned) { throw "Not pinned in packaging\constraints.txt: $($unpinned -join ', ')" }
$unused = @($pinned.Keys | Where-Object { -not $installed.ContainsKey($_) } | Sort-Object)
if ($unused) { throw "Pinned in packaging\constraints.txt but not installed (remove them): $($unused -join ', ')" }

# --- 4. App files ------------------------------------------------------------------------
Step 'App files, build info, precompiled bytecode'
$info = [ordered]@{
    name = 'LE Audio for Windows'; version = $AppVersion; commit = $GitCommit
    built = (Get-Date -Format 'yyyy-MM-dd HH:mm'); python = $PythonVersion
    bumble = $BumbleCommit; liblc3 = $Lc3Commit
}
# Its presence makes leaudio.paths treat this as the packaged app.
[IO.File]::WriteAllText((Join-Path $Runtime 'leaudio-app.json'), ($info | ConvertTo-Json))
Copy-Item (Join-Path $Root 'src\leaudio\app.ico') (Join-Path $AppDir 'app.ico')
New-Item -ItemType Directory -Force (Join-Path $AppDir 'docs') | Out-Null
foreach ($doc in 'INSTALL.md', 'USAGE.md', 'ROLLBACK.md') { Copy-Item (Join-Path $Root "docs\$doc") (Join-Path $AppDir 'docs') }
# The install folder is read-only for the user and this Python never writes
# bytecode (._pth mode), so compile everything now. unchecked-hash: valid
# whatever the installer does to file times.
$RuntimePython = Join-Path $Runtime 'python.exe'
Invoke-Native 'compileall' { & $RuntimePython -m compileall -q -j 0 --invalidation-mode unchecked-hash (Join-Path $Runtime 'Lib') }

# --- 5. Smoke test ------------------------------------------------------------------------
Step 'Smoke test with the bundled Python'
$smoke = @'
import sys, site
assert sys.flags.isolated and sys.flags.ignore_environment, sys.flags
assert not any("AppData" in p and "Roaming" in p for p in sys.path), sys.path
import leaudio.paths as p
assert p.PACKAGED, "leaudio-app.json not found"
import leaudio.tray, leaudio.service, leaudio.setup_window, leaudio.uninstall, leaudio.card_mode
import bumble.drivers.intel, bumble.transport.usb, lc3, usb1, libusb_package, pyaudiowpatch, pystray
import pycaw.pycaw, comtypes, winrt.windows.media.control, PIL.Image
import tkinter
assert tkinter.Tcl().eval("info patchlevel").startswith("8.6")
usb1.USBContext().open()  # loads libusb-1.0.dll
lc3.Encoder(7500, 48000, 1)
from leaudio import appicon
assert appicon.ICON_PATH.is_file()
print("ok:", p.APP_DIR, "Python", sys.version.split()[0], "Tk", tkinter.TkVersion)
'@
# A file, not -c: Windows PowerShell mangles double quotes inside native arguments.
$smokeFile = Join-Path $Build 'smoke_test.py'
[IO.File]::WriteAllText($smokeFile, $smoke)
$env:LEAUDIO_DATA_DIR = Join-Path $Build 'smoke-data'
try { Invoke-Native 'smoke test' { & $RuntimePython $smokeFile } -Show } finally { Remove-Item Env:LEAUDIO_DATA_DIR }
$size = (Get-ChildItem -Recurse $AppDir | Measure-Object -Sum Length).Sum / 1MB
Write-Host ("    app folder: {0:N0} MB, {1}" -f $size, $AppDir)

# --- 6. Installer -------------------------------------------------------------------------
if ($NoInstaller) { Write-Host 'Done (no installer: -NoInstaller).' -ForegroundColor Green; exit 0 }
Step "Installer (Inno Setup $InnoSetupVersion)"
$Iscc = Join-Path $InnoDir 'ISCC.exe'
if (-not (Test-Path $Iscc)) {
    $setup = Get-Pinned $InnoSetupUrl $InnoSetupSha256
    Assert-Signed $setup 'Pyrsys B.V.'
    # Portable mode, for this user only: no registry entries, no Start menu, no uninstaller.
    $innoArgs = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', '/PORTABLE=1', "/DIR=`"$InnoDir`"")
    $p = Start-Process $setup -ArgumentList $innoArgs -Wait -PassThru
    if ($p.ExitCode -ne 0 -or -not (Test-Path $Iscc)) { throw "Inno Setup install failed ($($p.ExitCode))" }
}
$OutDir = Join-Path $Build 'installer'
Invoke-Native 'ISCC' {
    & $Iscc /Qp "/DAppVersion=$AppVersion" "/DAppSource=$AppDir" "/DOutputDir=$OutDir" (Join-Path $Root 'packaging\installer.iss')
}
$installer = Get-ChildItem $OutDir -Filter "LE-Audio-for-Windows-$AppVersion-setup.exe"
Write-Host ("Done: {0} ({1:N1} MB)" -f $installer.FullName, ($installer.Length / 1MB)) -ForegroundColor Green
