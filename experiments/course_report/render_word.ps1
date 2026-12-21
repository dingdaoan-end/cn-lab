$ErrorActionPreference='Stop'
$path='D:\clone\aiglass\AIGlass_AR通信架构设计与实验报告_课程报告.docx'
$out='D:\clone\aiglass\experiments\course_report'
$word=New-Object -ComObject Word.Application
$before=$word.Documents.Count
$doc=$null
try {
    $word.DisplayAlerts=0
    $doc=$word.Documents.Open($path,$false,$false)
    $doc.Fields.Update() | Out-Null
    foreach($toc in $doc.TablesOfContents){$toc.Update()}
    $doc.Repaginate()
    foreach($toc in $doc.TablesOfContents){$toc.UpdatePageNumbers()}
    $doc.Save()
    $doc.ExportAsFixedFormat("$out\report.pdf",17)
    @{pages=$doc.ComputeStatistics(2)} | ConvertTo-Json | Set-Content -LiteralPath "$out\pagination.json" -Encoding utf8
    Write-Output "Rendered $($doc.ComputeStatistics(2)) pages"
} finally {
    if($null -ne $doc){$doc.Close(0)}
    if($before -eq 0){$word.Quit()}
    [Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
}
