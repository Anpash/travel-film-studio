param([switch]$SkipSpeech, [switch]$UpdateOnly)
$ErrorActionPreference='Stop'
Set-Location $PSScriptRoot
$homeDir=Join-Path $env:LOCALAPPDATA 'AnpashStories'
$python=Join-Path $homeDir 'venv\Scripts\python.exe'
function Confirm-ExitCode { if ($LASTEXITCODE -ne 0) {throw "Exit $LASTEXITCODE"} }
function Get-VerifiedFile($url,$path,$sha) {
    if ((Test-Path -LiteralPath $path) -and (Get-FileHash $path).Hash -eq $sha) {return}
    if (Test-Path -LiteralPath $path) {throw "Unexpected file: $path"}
    $tmp="$path.partial"
    Invoke-WebRequest $url -OutFile $tmp
    if ((Get-FileHash $tmp).Hash -ne $sha){throw "SHA256 mismatch: $tmp"}
    Move-Item -LiteralPath $tmp -Destination $path
}
if (!$UpdateOnly) {
    if (!(Test-Path $python)) {
        python -c "import sys,tkinter; assert sys.version_info[:2]==(3,15) and sys.maxsize>2**32"
        Confirm-ExitCode
        python -m venv "$homeDir\venv"
        Confirm-ExitCode
    }
    & $python -m pip install --only-binary=:all: -r requirements.txt
    Confirm-ExitCode
    New-Item -ItemType Directory -Force "$homeDir\video-tools" | Out-Null
    Copy-Item video-tools\package*.json "$homeDir\video-tools"
    npm.cmd ci --prefix "$homeDir\video-tools" --ignore-scripts --no-audit --no-fund
    Confirm-ExitCode
    if (!$SkipSpeech) {
        Get-VerifiedFile 'https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip' "$homeDir\cli.zip" 'ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b'
        Get-VerifiedFile 'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin' "$homeDir\model.bin" '394221709cd5ad1f40c46e6031ca61bce88931e6e088c188294c6d5a55ffa7e2'
        if (!(Test-Path "$homeDir\engine\Release\whisper-cli.exe")) {
            Expand-Archive "$homeDir\cli.zip" "$homeDir\engine"
        }
    }
}
& $python -B scripts/test-stories.py
Confirm-ExitCode
& $python -B scripts/test-video-studio.py
Confirm-ExitCode
& $python -B scripts/test-drone-motion.py
Confirm-ExitCode
$backup=Join-Path $homeDir ('backup-'+(Get-Date -Format 'yyyyMMdd-HHmmss-fff'))
foreach ($path in 'scripts/stories.py','scripts/story_video.py','scripts/drone_motion.py','scripts/video_timeline.py','scripts/video_studio.py','docs/video-studio.md','docs/stories.md','Руководство.html') {
    $target=Join-Path $homeDir (Split-Path $path -Leaf)
    if (Test-Path $target) {
        New-Item -ItemType Directory -Force $backup | Out-Null
        Copy-Item -LiteralPath $target -Destination $backup
    }
    Copy-Item -LiteralPath $path -Destination $target
}
Write-Output $homeDir
if (!(Test-Path "$env:ProgramFiles\VideoLAN\VLC\libvlc.dll")) {Write-Warning 'Install VLC x64 for video playback.'}
