# Native Windows 10/11 WinRT offline OCR helper (Windows.Media.Ocr) for OmniClipper.
# Runs via built-in Windows PowerShell 5.1 (.NET Framework WinRT interop) with zero external dependencies.
param(
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Paths
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    foreach ($tag in @("zh-Hans-CN", "zh-CN", "en-US")) {
        $lang = New-Object Windows.Globalization.Language($tag)
        if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
            $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            if ($null -ne $engine) { break }
        }
    }
}

$results = @()
foreach ($p in $Paths) {
    if (-not (Test-Path -LiteralPath $p)) {
        $results += @{ path = $p; ok = $false; text = ""; error = "file_not_found" }
        continue
    }
    if ($null -eq $engine) {
        $results += @{ path = $p; ok = $false; text = ""; error = "no_ocr_language_pack" }
        continue
    }
    try {
        $absPath = (Resolve-Path -LiteralPath $p).Path
        $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($absPath)) ([Windows.Storage.StorageFile])
        $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
        try {
            $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
            $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
            $ocrRes = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
            $lines = @()
            foreach ($ln in $ocrRes.Lines) {
                if ($ln.Text) { $lines += $ln.Text }
            }
            $results += @{ path = $p; ok = $true; text = ($lines -join "`n") }
        } finally {
            if ($null -ne $stream) { $stream.Dispose() }
        }
    } catch {
        $results += @{ path = $p; ok = $false; text = ""; error = $_.Exception.Message }
    }
}

ConvertTo-Json -InputObject @($results) -Compress -Depth 4
