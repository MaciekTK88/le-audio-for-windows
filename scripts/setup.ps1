# Sets up the project environment (no admin rights, does not touch the card):
#   1. Bumble in third_party/bumble at a pinned commit,
#   2. a Python virtual environment in .venv,
#   3. Bumble and the leaudio package installed in editable mode (-e).
#
# Run from the repository root:
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1

$ErrorActionPreference = 'Continue'

# Same commit as described in docs/FINDINGS.md. Change it only together with FINDINGS.
$BumbleRepo = 'https://github.com/google/bumble.git'
$BumbleCommit = 'c58b8f6bfbc853079f93d1ffef35966aaf9ad608'
$Lc3Repo = 'https://github.com/google/liblc3.git'
$Lc3Commit = 'f9c127fd35975a0494b9e187589501ee984dc4b6'

$Root = Split-Path -Parent $PSScriptRoot
$BumbleDir = Join-Path $Root 'third_party\bumble'
$Lc3Dir = Join-Path $Root 'third_party\liblc3'
$VenvDir = Join-Path $Root '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'

function Assert-LastExit([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: $What (exit code $LASTEXITCODE)" -ForegroundColor Red
        exit 1
    }
}

# --- 1. Bumble ---------------------------------------------------------------
if (-not (Test-Path (Join-Path $BumbleDir '.git'))) {
    Write-Host "Cloning Bumble into $BumbleDir"
    git clone --quiet $BumbleRepo $BumbleDir
    Assert-LastExit 'git clone Bumble'
}

git -C $BumbleDir cat-file -e "$BumbleCommit^{commit}" 2>$null
if ($LASTEXITCODE -ne 0) {
    git -C $BumbleDir fetch --quiet origin
    Assert-LastExit 'git fetch Bumble'
}

$head = (git -C $BumbleDir rev-parse HEAD).Trim()
if ($head -ne $BumbleCommit) {
    $dirty = git -C $BumbleDir status --porcelain
    if ($dirty) {
        Write-Warning "third_party/bumble has local changes, staying on $head instead of $BumbleCommit."
    } else {
        git -C $BumbleDir checkout --quiet $BumbleCommit
        Assert-LastExit 'git checkout Bumble'
    }
}
Write-Host "Bumble: $((git -C $BumbleDir rev-parse --short HEAD).Trim())"

# --- 2. venv -----------------------------------------------------------------
if (-not (Test-Path $VenvPython)) {
    Write-Host "Creating Python environment in $VenvDir"
    python -m venv $VenvDir
    Assert-LastExit 'python -m venv'
}

# --- 3. Packages -------------------------------------------------------------
# Bumble's build prints long setuptools warnings about package discovery.
# They are harmless; real failures still show up through the exit code.
& $VenvPython -m pip install --quiet --upgrade pip
Assert-LastExit 'pip upgrade'
& $VenvPython -m pip install --quiet -e $BumbleDir
Assert-LastExit 'pip install Bumble'
# liblc3 (LC3 codec) with its Python binding lc3py. There is no Windows wheel
# on PyPI, so build it here with MinGW-w64 gcc (meson and ninja come from pip).
# The resulting DLL only needs KERNEL32 and msvcrt.
if (-not (Test-Path (Join-Path $Lc3Dir '.git'))) {
    git clone --quiet $Lc3Repo $Lc3Dir
    Assert-LastExit 'git clone liblc3'
}
git -C $Lc3Dir cat-file -e "$Lc3Commit^{commit}" 2>$null
if ($LASTEXITCODE -ne 0) {
    git -C $Lc3Dir fetch --quiet origin
    Assert-LastExit 'git fetch liblc3'
}
git -C $Lc3Dir checkout --quiet $Lc3Commit
Assert-LastExit 'git checkout liblc3'
if (-not (Get-Command gcc -ErrorAction SilentlyContinue)) {
    Write-Host 'ERROR: gcc (MinGW-w64) is not on PATH; it is needed to build liblc3.' -ForegroundColor Red
    exit 1
}
$env:CC = 'gcc'
& $VenvPython -m pip install --quiet $Lc3Dir
Assert-LastExit 'pip install lc3py (liblc3)'

& $VenvPython -m pip install --quiet -e "$Root[test]"
Assert-LastExit 'pip install leaudio'

# Check that libusb (shipped by the libusb-package wheel) can be loaded.
& $VenvPython -c "import usb1, libusb_package; print('libusb:', libusb_package.get_library_path())"
Assert-LastExit 'loading libusb'

Write-Host ''
Write-Host 'Done. Next:' -ForegroundColor Green
Write-Host '  .venv\Scripts\leaudio-fetch-firmware   (downloads firmware into firmware\)'
Write-Host '  .venv\Scripts\leaudio-check-driver     (shows which driver the card uses)'
Write-Host '  .venv\Scripts\leaudio-card-info        (after switching the card to WinUSB)'
Write-Host '  .venv\Scripts\leaudio-earbuds-info     (pair earbuds from the command line)'
Write-Host '  .venv\Scripts\leaudio-tone             (test tone on both earbuds)'
