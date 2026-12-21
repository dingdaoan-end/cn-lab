$ErrorActionPreference='Stop'
$word=New-Object -ComObject Word.Application
$before=$word.Documents.Count
$doc=$null
try {
 $doc=$word.Documents.Open('D:\clone\aiglass\AIGlass_AR通信架构设计与实验报告_课程报告.docx',$false,$true)
 $issues=@();$heads=@()
 foreach($p in $doc.Paragraphs){
  if($p.OutlineLevel -le 3){$heads+=@{text=$p.Range.Text.Trim();number=$p.Range.ListFormat.ListString}}
 }
 for($ti=1;$ti -le $doc.Tables.Count;$ti++){
  $t=$doc.Tables.Item($ti)
  foreach($row in $t.Rows){
   $a=$row.Range.Duplicate;$a.Collapse(1)
   $b=$row.Range.Duplicate;$b.End=$b.End-1;$b.Collapse(0)
   $sp=$a.Information(3);$ep=$b.Information(3)
   if($sp -ne $ep){$issues+=@{table=$ti;row=$row.Index;start=$sp;end=$ep}}
  }
 }
 @{pages=$doc.ComputeStatistics(2);split_rows=$issues;headings=$heads} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath 'D:\clone\aiglass\experiments\course_report\word_revision_checks.json' -Encoding utf8
} finally {
 if($null -ne $doc){$doc.Close(0)}
 if($before -eq 0){$word.Quit()}
 [Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
}
