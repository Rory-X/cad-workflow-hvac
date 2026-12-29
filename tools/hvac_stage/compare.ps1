param([Parameter(Mandatory)][string]$BaseFile,[Parameter(Mandatory)][string]$OtherFile)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
[System.Text.Encoding]::RegisterProvider([System.Text.CodePagesEncodingProvider]::Instance)
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
$dll=Join-Path $workflowRoot 'bin\ACadSharp.dll'
if((Get-FileHash -LiteralPath $dll).Hash -ne '35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5'){throw 'reader'}
[void][Reflection.Assembly]::LoadFrom($dll)
function Read-Top([string]$name) {
  $sha=(Get-FileHash -LiteralPath $name).Hash.ToLowerInvariant()
  $reader=[ACadSharp.IO.DwgReader]::new($name)
  $reader.Configuration.KeepUnknownEntities=$true
  try{$doc=$reader.Read()}finally{$reader.Dispose()}
  $rows=@{}
  foreach($obj in $doc.Entities){
    $id=$obj.Handle.ToString('X');$t=$obj.GetType().Name
    if($t -eq 'UnknownEntity'){$t=$obj.DxfClass.DxfName}
    $key=$null;$label=$null;$alignment=$null
    switch($t){
      'Line' {$key=$obj.StartPoint.ToString()+'|'+$obj.EndPoint.ToString()}
      'Insert' {$key=$obj.InsertPoint.ToString()+'|'+$obj.Block.Name}
      'TextEntity' {
        $key=$obj.InsertPoint.ToString()
        $alignment=$obj.AlignmentPoint
        $label=(@($obj.HorizontalAlignment,$obj.VerticalAlignment,$obj.Rotation,$obj.Style.Name,$obj.Height,$obj.Value) -join '|')
      }
      'MText' {$key=$obj.InsertPoint.ToString()+'|'+$obj.Value}
      'Circle' {$key=$obj.Center.ToString()+'|'+$obj.Radius}
      'Arc' {$key=$obj.Center.ToString()+'|'+$obj.Radius}
      'LwPolyline' {
        $s=[Text.StringBuilder]::new()
        foreach($v in $obj.Vertices){[void]$s.Append(('{0:F3},{1:F3},{2:F5};' -f $v.Location.X,$v.Location.Y,$v.Bulge))}
        $key=$s.ToString()
      }
    }
    $rows.Add($id,@([string]$obj.Layer.Name,[string]$t,$key,$label,$alignment))
  }
  if($rows.Count -ne $doc.Entities.Count){throw 'count'}
  return @{info=@{sha256=$sha;top=$rows.Count;layer_count=$doc.Layers.Count;units=[string]$doc.Header.InsUnits;layouts=@($doc.Layouts|ForEach-Object {$_.Name}|Sort-Object)};rows=$rows}
}
$a=Read-Top $BaseFile; $b=Read-Top $OtherFile
$missing=0;$changed=0;$sample=0;$delta=0;$insertOnly=0;$submicron=0;$added=@{};$examples=[Collections.Generic.List[object]]::new()
foreach($id in ($a.rows.Keys|Sort-Object)){
  $original=$a.rows[$id];$candidate=$b.rows[$id];$reason=$null;$dz=$null
  if(!$candidate){$missing++;$reason='missing'}
  elseif($original[0] -cne $candidate[0] -or $original[1] -cne $candidate[1]){$changed++;$reason='layer_or_class'}
  elseif($null -ne $original[2]){
    $sample++
    if($original[2] -cne $candidate[2] -or $original[3] -cne $candidate[3] -or [string]$original[4] -cne [string]$candidate[4]){
      $delta++;$reason='sampled_fields'
      if($original[1] -eq 'TextEntity' -and $original[3] -ceq $candidate[3]) {
        $f=$original[4];$s=$candidate[4]
        if([string]$f -ceq [string]$s){$insertOnly++;$reason='text_insert_changed_same_alignment_content_style'}
        elseif($original[2] -ceq $candidate[2] -and $f.X -eq $s.X -and $f.Y -eq $s.Y -and [Math]::Abs($s.Z-$f.Z) -lt 0.000001){
          $dz=$s.Z-$f.Z;$submicron++;$reason='alignment_z_delta_below_1e-6_units'
        }
      }
    }
  }
  if($reason -and $examples.Count -lt 24){$examples.Add(@{handle=$id;kind=$original[1];reason=$reason;alignment_delta_z=$dz})}
}
foreach($id in $b.rows.Keys){if(!$a.rows.ContainsKey($id)){$added[$b.rows[$id][1]]++}}
@{source=$a.info;candidate=$b.info;missing=$missing;layer_or_type_changes=$changed;matched=$a.rows.Count-$missing-$changed;sampled=$sample;sampled_differences=$delta;text_insert_only=$insertOnly;small_alignment_z_only=$submicron;added=$added;examples=$examples}|ConvertTo-Json -Depth 6 -Compress
