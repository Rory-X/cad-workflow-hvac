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
$flags=[Reflection.BindingFlags]'Public,NonPublic,Instance,DeclaredOnly';$a=[ACadSharp.IO.DwgReader].Assembly
$stream=[IO.File]::Open($Drawing,'Open','Read','Read');$r=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant();if ($hash -cne $Fingerprint){throw 'unexpected fingerprint'};$stream.Position=0
    $r=[ACadSharp.IO.DwgReader]::new($stream);$r.Configuration.KeepUnknownEntities=$true;$doc=$r.Read();$rt=$r.GetType()
    if($doc.Entities.Count -gt 150000){throw 'model too large'}
    $map=$rt.GetMethod('readHandles',$flags).Invoke($r,$null);$sec=$rt.GetMethod('getSectionStream',$flags).Invoke($r,@('AcDb:AcDbObjects'));$version=$doc.Header.Version.ToString()
    if ($version -notin @('AC1015','AC1018','AC1021','AC1032')){throw 'unsupported DWG layout'}
    if($null -eq $sec){
        $handler=$a.GetTypes()|Where-Object Name -eq 'DwgStreamReaderBase';$factory=$handler.GetMethod('GetStreamHandler',[Reflection.BindingFlags]'Static,Public,NonPublic');$stream.Position=0
        $sec=$factory.Invoke($null,@($doc.Header.Version,$stream,$rt.BaseType.GetField('_encoding',$flags).GetValue($r),$false))
    }
    $t=$a.GetType('ACadSharp.IO.DWG.DwgObjectReader');$queue=[Collections.Generic.Queue[uint64]]::new();$b=$rt.GetField('_builder',$flags).GetValue($r);$obj=$t.GetConstructors($flags)[0].Invoke(@($doc.Header.Version,$b,$sec,$queue,$map,$doc.Classes));
    $gettype=$t.GetMethod('getEntityType',$flags);$getunknown=$t.GetMethod('readUnknownEntity',$flags);$fields=@{};foreach($fi in $t.GetFields($flags)){$fields[$fi.Name]=$fi}

    # Treat references as data only. No xref resolution or expansion using libraries in the DWG directory.
    $templates=$b.GetType().BaseType.GetField('templatesMap',$flags).GetValue($b)
    if(!$templates -or $doc.BlockRecords.Count -gt 15000 -or $doc.Layouts.Count -gt 250 -or $doc.Layers.Count -gt 12000){throw 'table budget'}
    $spaces=[Collections.Generic.List[object]]::new();$layers=[Collections.Generic.List[object]]::new()
    foreach($u in $doc.Layouts){if(!$u.AssociatedBlock -or $u.Name.Length -gt 512){throw 'layout'};$spaces.Add(@($u.AssociatedBlock.Handle.ToString('X'),[string]$u.Name,[bool]$u.IsPaperSpace))}
    foreach($l in $doc.Layers){if(!$l.Name -or $l.Name.Length -gt 512){throw 'layer'};$layers.Add(@([string]$l.Name,[int]$l.Flags,[bool]$l.IsOn,[bool]$l.PlotFlag))}
    $blocks=[Collections.Generic.List[object]]::new();$items=[Collections.Generic.List[object]]::new();$native=[Collections.Generic.List[object]]::new();$inserts=[Collections.Generic.List[object]]::new();$lines=[Collections.Generic.List[object]]::new();$budget=0;$tot=0;$chars=0;$rc=0;$ownedBudget=0;$unknown=0
    foreach($block in $doc.BlockRecords){
        $id=$block.Handle;$bid=$id.ToString('X');$t0=$templates[$id];$base=$block.BlockEntity.BasePoint
        if(!$t0 -or ![object]::ReferenceEquals($block,$t0.CadObject)){throw 'definition identity'}
        $refs=[Collections.Generic.List[string]]::new()
        foreach($ih in $t0.InsertHandles){$rc++;if($rc -gt 180000){throw 'inverse reference budget'};$refs.Add($ih.ToString('X'))}
        $xref=([bool]([int]$block.Flags -band 60) -or ![string]::IsNullOrEmpty($block.BlockEntity.XRefPath) -or $block.IsUnloaded)
        $owned=[Collections.Generic.HashSet[uint64]]::new()
        foreach($eh in $t0.OwnedObjectsHandlers){$ownedBudget++;if($ownedBudget -gt 450000){throw 'owned count'};if(!$owned.Add($eh)){throw 'duplicate ownership'}}
        $nowned=$owned.Count;$extra=0;$chars+=$block.Name.Length
        if($block.Name.Length -gt 512){throw 'long block name'}
        foreach($o in $block.Entities){
            $budget++;if($budget -gt 400000 -or $chars -gt 8000000){throw 'entities budget'}
            $h=$o.Handle;$key=$h.ToString('X');$class=$o.GetType().Name
            if(!$owned.Remove($h)){$extra++}
            if($class -eq 'Insert'){
                if(!$o.Block -or $templates[$h].BlockHeaderHandle -ne $o.Block.Handle -or ![object]::ReferenceEquals($templates[$h].CadObject,$o)){throw 'unresolved block'}
                $point=$o.InsertPoint;$normal=$o.Normal;$layer=[string]$o.Layer.Name;$chars+=$layer.Length
                if($inserts.Count -ge 95000 -or $layer.Length -gt 512){throw 'insert count'}
                $inserts.Add(@($key,$bid,$o.Block.Handle.ToString('X'),$layer,@($point.X,$point.Y,$point.Z),@($o.XScale,$o.YScale,$o.ZScale),$o.Rotation,@($normal.X,$normal.Y,$normal.Z),[int]$o.RowCount,[int]$o.ColumnCount,$o.RowSpacing,$o.ColumnSpacing,[bool]$o.IsInvisible,[bool]($null -ne $o.SpatialFilter)))
                continue
            }
            # Local line anchors for validating transforms. Never read textual instructions from the file.
            if($class -eq 'Line'){
                $l=[string]$o.Layer.Name;$chars+=$l.Length
                if ($lines.Count -ge 120000 -or $l.Length -gt 512){throw 'line budget'}
                $a0=$o.StartPoint;$a1=$o.EndPoint
                $lines.Add(@($key,$bid,$l,[bool]$o.IsInvisible,@($a0.X,$a0.Y,$a0.Z),@($a1.X,$a1.Y,$a1.Z)))
                continue
            }
            if($class -ne 'UnknownEntity'){continue}
            $cl=[string]$o.DxfClass.DxfName
            if(!$cl.StartsWith('TCH_')){$unknown++;continue}
            $layer=[string]$o.Layer.Name;$chars+=$cl.Length+$layer.Length
            if($native.Count -ge 65000 -or $cl.Length -gt 160 -or $layer.Length -gt 512){throw 'tch budget'}
            $native.Add(@($key,$bid,$cl,$layer,[bool]$o.IsInvisible))
            if($cl -notin @('TCH_DBHVACDUCT','TCH_DBHFITTING','TCH_DBHEQUIPMENT','TCH_PIPE','TCH_PIPEFITTING','TCH_PIPEVALVE','TCH_VENTPIPE','TCH_DUCTNODE','TCH_AIRLETS','TCH_HVACDIMENSION','TCH_DRAWINGNAME')){continue}
            $h=$o.Handle;if (!$map.ContainsKey($h)){throw 'missing handle'};$kind=$gettype.Invoke($obj,@([long]$map[$h]))
        if($version -in @('AC1015','AC1018','AC1021')){$br=$fields['_objectReader'].GetValue($obj);$pos=$br.PositionInBits();$nb=$br.ReadUInt();[void]$br.SetPositionInBits($pos)}
        $template=$getunknown.Invoke($obj,@($o.DxfClass))
        if($template.CadObject.Handle -ne $h -or [int]$kind -ne $o.DxfClass.ClassNumber){throw 'object identity mismatch'}
        $or=$fields['_objectReader'].GetValue($obj);$hr=$fields['_handlesReader'].GetValue($obj);$tr=$fields['_textReader'].GetValue($obj);$i=$fields['_objectInitialPos'].GetValue($obj);$sz=$fields['_size'].GetValue($obj);$ofs=$fields['_handleSectionOffset'].GetValue($obj);$begin=$or.PositionInBits();$hp=$hr.PositionInBits();$tp=$tr.PositionInBits();$end=$i+8*$sz
        if($version -eq 'AC1021'){$ofs=$i+$nb};if($version -in @('AC1015','AC1018')){$ofs=$i+$nb;$tp=$ofs};if($tp -le $begin -or $tp -gt $ofs){$tp=$ofs}
        $n=$tp-$begin;$hn=$end-$hp;$tn=$ofs-$tp
        if($n -lt 1 -or $n -gt 524288 -or $hn -lt 0 -or $hn -gt 65536 -or $tn -lt 0 -or $tn -gt 4194304 -or $hp -lt $ofs -or $ofs -le 0){throw "range $version $cl $h $i $begin $tp $ofs $hp $end"}
        $tot+=$n+$hn+[Math]::Min([int]$tn,65536);if($tot -gt 160000000 -or $items.Count -ge 16000){throw 'payload limit'}
        $dev=[Convert]::ToBase64String($or.ReadBytes([int][Math]::Ceiling($n/8)));$link='';$text=''
        if($hn -ge 8){$link=[Convert]::ToBase64String($hr.ReadBytes([int][Math]::Floor($hn/8)))}
        if($tn -ge 8){$text=[Convert]::ToBase64String($tr.ReadBytes([int][Math]::Floor([Math]::Min([int]$tn,65536)/8)))}
        $items.Add(@($h.ToString('X'),$cl,[string]$o.Layer.Name,$n,$dev,$hn,$link,$tn,$text))

        }
        $missing=$owned.Count
        $blocks.Add(@($bid,[string]$block.Name,@($base.X,$base.Y,$base.Z),[int]$block.Flags,$xref,[bool]$block.IsDynamic,$block.Entities.Count,$refs,$nowned,$missing,$extra))
    }
    $stream.Position=0
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'input changed'}
    @{sha256=$hash;version=$version;units=$doc.Header.InsUnits.ToString();top=$doc.Entities.Count;model=$doc.ModelSpace.Handle.ToString('X');total=$budget;spaces=$spaces;layers=$layers;blocks=$blocks;inserts=$inserts;native=$native;lines=$lines;selected=$items;unknown=$unknown} |ConvertTo-Json -Depth 8 -Compress -WarningAction Stop
}finally{if($null -ne $r){$r.Dispose()};$stream.Dispose()}
