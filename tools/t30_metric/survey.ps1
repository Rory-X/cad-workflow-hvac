param(
    [Parameter(Mandatory)][string]$Drawing,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$Fingerprint
)
# Version-pinned internal read-only section bridge. File content is never code.
# The public resolver applies narrower allowlists and checks all source hashes.
$ErrorActionPreference = 'Stop'
$full = [IO.Path]::GetFullPath($Drawing)
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
$samples = if ($env:CAD_WF_SELECTED_TANGENT -match '^[a-zA-Z]:\\.+') {
    Join-Path $env:CAD_WF_SELECTED_TANGENT 'Samples\'
}
$allowed = @("$workflowRoot\runs\","$workflowRoot\inbox\","$workflowRoot\projects\SampleProject\",$samples,"$workflowRoot\validation\t30_h13\20261213-verified\DWG\")
if (($full -ne $Drawing.Replace('/','\')) -or ($full.Substring(2).Contains(':')) -or !($full.EndsWith('.dwg',[StringComparison]::OrdinalIgnoreCase)) -or !($allowed | Where-Object {$_ -and $full.StartsWith($_,[StringComparison]::OrdinalIgnoreCase)})) {throw 'drawing path'}
$it=Get-Item -LiteralPath $full
if ($it.Length -gt 100MB -or $it.Length -lt 64){throw 'drawing size'}
while ($null -ne $it) {
    if ($it.Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'unexpected link'}
    if ($it.PSIsContainer) {$it=$it.Parent} else {$it=$it.Directory}
}
# Emits only data. Never writes, executes input, initializes AutoCAD or loads third-party files from DWG folders.
$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
[Threading.Thread]::CurrentThread.CurrentCulture=[Globalization.CultureInfo]::InvariantCulture
$dll=Join-Path $workflowRoot 'bin\ACadSharp.dll'
$expected='35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5'
$lib=[IO.File]::Open($dll,'Open','Read','Read')
try {
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($lib)) -ne $expected){throw 'reader'}
    [Text.Encoding]::RegisterProvider([Text.CodePagesEncodingProvider]::Instance)
    [void][Reflection.Assembly]::LoadFrom($dll)
} finally {$lib.Dispose()}
$stream=[IO.File]::Open($Drawing,'Open','Read','Read'); $reader=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
    if($hash -cne $Fingerprint){throw 'hash'}
    $stream.Position=0;$reader=[ACadSharp.IO.DwgReader]::new($stream);$reader.Configuration.KeepUnknownEntities=$true;$doc=$reader.Read()
    if($doc.Entities.Count -gt 150000 -or $doc.BlockRecords.Count -gt 15000){throw 'file budget'}
$bridge=[Collections.Generic.List[object]]::new();$polys=[Collections.Generic.List[object]]::new();$count=0;$scan=0
foreach($o in $doc.Entities){
 if($o.Layer.Name.Length -gt 512){throw 'layer length'};$id=$o.Handle.ToString('X');$kind=$o.GetType().Name
 if($kind -in @('DimensionAligned','DimensionLinear')){
   if($bridge.Count -gt 10000){throw 'dimension limit'}
   if($o.Style.Name.Length -gt 512 -or $o.Text.Length -gt 512){throw 'dimension text'}; $p=$o.FirstPoint;$q=$o.SecondPoint;$n=$o.Normal;$txt=[Collections.Generic.List[object]]::new();$b=$o.Block;$rot=if($kind -eq 'DimensionLinear'){$o.Rotation}else{$null}
   if($null -ne $b -and $b.Entities.Count -le 512){foreach($t in $b.Entities){$scan++;if($scan -gt 150000){throw 'dimension entities limit'};if($t.GetType().Name -in @('MText','TextEntity')){if($txt.Count -gt 5 -or $t.Value.Length -gt 512){throw 'text bounds'};$txt.Add(@($t.Handle.ToString('X'),[string]$t.Value))}}}
   $bridge.Add([ordered]@{id=$id;layer=$o.Layer.Name;class=$kind;a=@($p.X,$p.Y,$p.Z);b=@($q.X,$q.Y,$q.Z);normal=@($n.X,$n.Y,$n.Z);angle=$rot;display=$txt;block=if($null -ne $b){$b.Handle.ToString('X')}else{$null};override=[bool]$o.HasStyleOverride;custom=[string]$o.Text;style=$o.Style.Name;base_factor=$o.Style.LinearScaleFactor;rounding=$o.Style.Rounding;precision=$o.Style.DecimalPlaces;format=[string]$o.Style.LinearUnitFormat;hidden=[bool]$o.IsInvisible});continue
 }
 if ($kind -ne 'LwPolyline' -or $o.IsInvisible){continue}
 if($polys.Count -gt 45000){throw 'outlines limit'}; $n=$o.Normal;$pts=[Collections.Generic.List[object]]::new()
 foreach($v in $o.Vertices){$count++;if($count -gt 150000){throw 'vertex limit'};$pts.Add(@($v.Location.X,$v.Location.Y,$v.Bulge))}
 $polys.Add(@($id,[string]$o.Layer.Name,@($n.X,$n.Y,$n.Z),$o.Elevation,[bool]$o.IsClosed,$pts))
}
$stream.Position=0;if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'changed'}
[ordered]@{sha256=$hash;version=[string]$doc.Header.Version;units=[string]$doc.Header.InsUnits;header_measurement=[string]$doc.Header.MeasurementUnits;top=$doc.Entities.Count;dimensions=$bridge;outlines=$polys}|ConvertTo-Json -Depth 8 -Compress -WarningAction Stop
} finally {if($null -ne $reader){$reader.Dispose()};$stream.Dispose()}
