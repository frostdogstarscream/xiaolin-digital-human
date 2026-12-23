$ErrorActionPreference='Stop'
$destination=Join-Path (Get-Location) 'output/xiaolin-pauses-g01'
if (Test-Path "$destination/q0.wav") { throw 'Use a fresh output directory' }
New-Item -ItemType Directory -Force -Path $destination | Out-Null
Add-Type -AssemblyName System.Speech
$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
 $voice.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::Female,[System.Speech.Synthesis.VoiceAge]::Adult,0,[System.Globalization.CultureInfo]::GetCultureInfo('zh-CN'))
 if ($voice.Voice.Culture.Name -ne 'zh-CN') { throw 'No zh voice' }
 $voice.Voice.Name
 $fmt=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
 $i=0
 foreach ($q in ('["\u8bf7\u5e2e\u6211\u628a","\u8fd9\u53e5\u8bdd\u7ffb\u8bd1\u6210\u82f1\u6587","\u5982\u679c\u660e\u5929\u4e0b\u96e8","\u6211\u51fa\u95e8\u5e94\u8be5\u5e26\u4ec0\u4e48","\u6211\u60f3\u95ee\u4e00\u4e0b","\u9644\u8fd1\u6709\u6ca1\u6709\u5730\u94c1\u7ad9","\u8bf7\u7528\u4e00\u53e5\u8bdd\u4ecb\u7ecd\u5317\u4eac","\u518d\u4ecb\u7ecd\u4e00\u4e0b\u4e0a\u6d77","\u8bf7\u7ed9\u6211\u8bb2\u4e2a\u6545\u4e8b","\u8981\u9002\u5408\u4e09\u5c81\u7684\u5c0f\u670b\u53cb","\u661f\u671f\u516d\u53bb\u516c\u56ed","\u8fd8\u662f\u661f\u671f\u5929\u53bb","\u4f60\u80fd\u542c\u5230\u6211\u7684\u58f0\u97f3\u5417","\u4eca\u5929\u662f\u661f\u671f\u51e0","\u8bf7\u7528\u4e00\u53e5\u8bdd\u89e3\u91ca\u4ec0\u4e48\u662f\u5149\u5408\u4f5c\u7528","\u8bf7\u7b80\u77ed\u56de\u7b54\u592a\u9633\u4ece\u54ea\u91cc\u5347\u8d77"]'|ConvertFrom-Json)) {
  $voice.SetOutputToWaveFile("$destination/q$i.wav",$fmt)
  $voice.Speak($q)
  $voice.SetOutputToNull()
  $i++
 }
 Write-Output $i
} finally { $voice.Dispose() }
