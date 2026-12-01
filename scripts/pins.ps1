# Pinned versions, shared by setup.ps1 (developer environment) and
# build_app.ps1 (installer). Dot-source it: . "$PSScriptRoot\pins.ps1"
#
# Bumble and liblc3: the commits everything was measured with (docs/FINDINGS.md).
# Change them only together with FINDINGS.
$BumbleRepo = 'https://github.com/google/bumble.git'
$BumbleCommit = 'c58b8f6bfbc853079f93d1ffef35966aaf9ad608'
$Lc3Repo = 'https://github.com/google/liblc3.git'
$Lc3Commit = 'f9c127fd35975a0494b9e187589501ee984dc4b6'

# The packaged app (build_app.ps1). Python's minor version must match the
# developer environment (.venv), which builds the wheels and is what the
# tests run on. SHA-256 values were taken on first download (2026-12-01);
# python.exe inside the zip also carries the Python Software Foundation's
# Authenticode signature, which build_app.ps1 checks.
$PythonVersion = '3.13.14'
$PythonEmbedUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
$PythonEmbedSha256 = '90b4e5b9898b72d744650524bff92377c367f44bd5fbd09e3148656c080ad907'
# Tcl/Tk for tkinter (the pairing and setup windows); not in the embeddable zip.
$PythonTclTkUrl = "https://www.python.org/ftp/python/$PythonVersion/amd64/tcltk.msi"
$PythonTclTkSha256 = '74972be1ae71eeb219b9f5d68158040bf395bb0e92f8bc02288991231475bbef'
# Inno Setup compiler, installed in portable mode into third_party/innosetup.
# The SHA-256 matches the digest GitHub lists for the release asset.
$InnoSetupVersion = '7.1.1'
$InnoSetupUrl = 'https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe'
$InnoSetupSha256 = '8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0'
