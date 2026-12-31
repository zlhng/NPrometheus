param([string]$Pdf)
$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Data.Pdf.PdfDocument,Windows.Data.Pdf,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.InMemoryRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$generic=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'} | Select-Object -First 1
function Resolve-Operation($op,$type){
    $task=$generic.MakeGenericMethod($type).Invoke($null,@($op))
    $task.GetAwaiter().GetResult()
}
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new('zh-CN'))
if(!$engine){throw 'Install Chinese OCR'}
$file=Resolve-Operation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Pdf)) ([Windows.Storage.StorageFile])
$doc=Resolve-Operation ([Windows.Data.Pdf.PdfDocument]::LoadFromFileAsync($file)) ([Windows.Data.Pdf.PdfDocument])
$dir=Join-Path $PSScriptRoot ('out/ocr/'+(Get-FileHash $Pdf).Hash.ToLower())
New-Item -ItemType Directory -Force $dir | Out-Null
$doc.PageCount | Set-Content "$dir/pages" -Encoding ascii
for($i=0;$i -lt $doc.PageCount;$i++){
    $dest="$dir/$($i+1).txt"
    if(Test-Path $dest){continue}
    $page=$doc.GetPage($i)
    $stream=[Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
    $options=[Windows.Data.Pdf.PdfPageRenderOptions]::new()
    $options.DestinationWidth=1600
    $action=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'} | Select-Object -First 1
    $action.Invoke($null,@($page.RenderToStreamAsync($stream,$options))).Wait()
    $stream.Seek(0)
    $decoder=Resolve-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap=Resolve-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result=Resolve-Operation ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    [IO.File]::WriteAllText("$dest.part",($result.Lines.Text -join [Environment]::NewLine))
    Move-Item -LiteralPath "$dest.part" -Destination $dest
    $bitmap.Dispose()
    $page.Dispose()
    $stream.Dispose()
    if($i%20 -eq 0){"Page $($i+1) of $($doc.PageCount) recognized $((Get-Item $dest).Length) UTF-8 bytes"}
}


'ready' | Set-Content "$dir/complete" -Encoding ascii

