# Run from the project root under Windows PowerShell with a zh-CN desktop voice.
$ErrorActionPreference='Stop'
$destination=Join-Path (Get-Location) 'output/knowledge-m31'
if (Test-Path "$destination/clips.json") { throw 'Use a fresh evaluation workspace to preserve existing evidence.' }
New-Item -ItemType Directory -Force -Path $destination | Out-Null
Add-Type -AssemblyName System.Speech
$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female,[System.Speech.Synthesis.VoiceAge]::Adult,0,[System.Globalization.CultureInfo]::GetCultureInfo('zh-CN'))
    if ($voice.Voice.Culture.Name -ne 'zh-CN') { throw 'No Mandarin voice' }
    $voice.Voice.Name
    $env:PYTHONUTF8='1'
    $json=python -B -c "import sys,json;sys.path.insert(0,'ai-knowledge/experiments/m31');from fixtures import QUESTIONS;print(json.dumps(QUESTIONS))"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot load questions' }
    $i=0
    foreach ($q in ($json | ConvertFrom-Json)) {
        $voice.SetOutputToWaveFile("$destination/q$i.wav")
        $voice.Speak($q)
        $voice.SetOutputToNull()
        $i++
    }
    python -B "$PSScriptRoot/fixtures.py"
    if ($LASTEXITCODE -ne 0) { throw 'Cannot build PCM clips' }
} finally {
    $voice.Dispose()
}
