$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
$app=New-Object -ComObject PowerPoint.Application
$before=$app.Presentations.Count
$pres=$null
$outDir='D:\clone\aiglass\experiments\clean_narrative'
try {
 $pres=$app.Presentations.Open('D:\clone\aiglass\AIGlass_智能眼镜弱网通信答辩.pptx',$true,$false,$false)
 $pres.Export((Join-Path $outDir 'preview'),'PNG',1920,1080)
 $issues=@()
 $bounds=@()
 for($i=1;$i -le $pres.Slides.Count;$i++){
  foreach($sh in $pres.Slides.Item($i).Shapes){
   if($sh.Left -lt -0.8 -or $sh.Top -lt -0.8 -or ($sh.Left+$sh.Width) -gt ($pres.PageSetup.SlideWidth+0.8) -or ($sh.Top+$sh.Height) -gt ($pres.PageSetup.SlideHeight+0.8)){
    $bounds+=@{page=$i;name=$sh.Name;left=$sh.Left;top=$sh.Top;width=$sh.Width;height=$sh.Height}
   }
   if($sh.HasTextFrame -eq -1 -and $sh.TextFrame.HasText -eq -1){
    $bh=$sh.TextFrame2.TextRange.BoundHeight;$bw=$sh.TextFrame2.TextRange.BoundWidth
    $ah=$sh.Height-$sh.TextFrame2.MarginTop-$sh.TextFrame2.MarginBottom
    $aw=$sh.Width-$sh.TextFrame2.MarginLeft-$sh.TextFrame2.MarginRight
    if($bh -gt $ah+1.0 -or $bw -gt $aw+1.0){$issues+=@{page=$i;name=$sh.Name;text=$sh.TextFrame.TextRange.Text;bound_h=$bh;avail_h=$ah;bound_w=$bw;avail_w=$aw}}
   }
   if($sh.HasTable -eq -1){
    for($r=1;$r -le $sh.Table.Rows.Count;$r++){
     for($c=1;$c -le $sh.Table.Columns.Count;$c++){
      $cs=$sh.Table.Cell($r,$c).Shape
      $bh=$cs.TextFrame2.TextRange.BoundHeight;$bw=$cs.TextFrame2.TextRange.BoundWidth
      $ah=$cs.Height-$cs.TextFrame2.MarginTop-$cs.TextFrame2.MarginBottom
      $aw=$cs.Width-$cs.TextFrame2.MarginLeft-$cs.TextFrame2.MarginRight
      if($bh -gt $ah+1.0 -or $bw -gt $aw+1.0){$issues+=@{page=$i;name="table $r,$c";text=$cs.TextFrame.TextRange.Text;bound_h=$bh;avail_h=$ah;bound_w=$bw;avail_w=$aw}}
     }
    }
   }
  }
 }
 @{slides=$pres.Slides.Count;issues=$issues;overflow_count=$issues.Count;bounds_issues=$bounds;bounds_issue_count=$bounds.Count;render_pixels=@(1920,1080)} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $outDir 'office_qa.json') -Encoding utf8
}finally{
 if($null -ne $pres){$pres.Close()}
 if($before -eq 0){$app.Quit()}
 [Runtime.InteropServices.Marshal]::ReleaseComObject($app) | Out-Null
}
