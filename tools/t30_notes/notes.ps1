param(
    [Parameter(Mandatory)][string]$Drawing,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-f]{64}$')][string]$Fingerprint
)
# Version-pinned internal read-only section bridge. File content is never code.
# The public resolver applies narrower allowlists and checks all source hashes.
$ErrorActionPreference = 'Stop'
$full = [IO.Path]::GetFullPath($Drawing)
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
$allowed = @("$workflowRoot\runs\","$workflowRoot\inbox\")
if (($full -ne $Drawing.Replace('/','\')) -or ($full.Substring(2).Contains(':')) -or !($full.EndsWith('.dwg',[StringComparison]::OrdinalIgnoreCase)) -or !($allowed | Where-Object {$full.StartsWith($_,[StringComparison]::OrdinalIgnoreCase)})) {throw 'drawing path'}
$it=Get-Item -LiteralPath $full
if ($it.Length -gt 64MB -or $it.Length -lt 64 -or $it.PSIsContainer){throw 'drawing size'}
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
    if($null -eq $sec -or $version -ne 'AC1032'){throw 'AC1032 only'}
    $t=$a.GetType('ACadSharp.IO.DWG.DwgObjectReader');$queue=[Collections.Generic.Queue[uint64]]::new();$b=$rt.GetField('_builder',$flags).GetValue($r);$obj=$t.GetConstructors($flags)[0].Invoke(@($doc.Header.Version,$b,$sec,$queue,$map,$doc.Classes));
    $gettype=$t.GetMethod('getEntityType',$flags);$getunknown=$t.GetMethod('readUnknownEntity',$flags);$fields=@{};foreach($fi in $t.GetFields($flags)){$fields[$fi.Name]=$fi}

    # Treat references as data only. No xref resolution or expansion using libraries in the DWG directory.
    $templates=$b.GetType().BaseType.GetField('templatesMap',$flags).GetValue($b)
    if(!$templates -or $doc.BlockRecords.Count -gt 15000 -or $doc.Layouts.Count -gt 250 -or $doc.Layers.Count -gt 12000){throw 'table budget'}
    $items=[Collections.Generic.List[object]]::new();$pipes=[Collections.Generic.List[object]]::new();$tot=0;$reactorBudget=0;$budget=0
    $classes=@('TCH_TEXT','TCH_MTEXT','TCH_PIPEMULTDIM','TCH_DIMENSION2','TCH_ELEVATION','TCH_EQUIPMENT','TCH_MULTILEADER','TCH_ARROW','TCH_SHEET','TCH_SYMB_SECTION')
    foreach($block in $doc.BlockRecords){
        $bid=$block.Handle.ToString('X')
        foreach($o in $block.Entities){
            $budget++; if($budget -gt 400000){throw 'entities budget'}
            $class=$o.GetType().Name
            if($class -ne 'UnknownEntity'){continue}
            $cl=[string]$o.DxfClass.DxfName
            if($cl -cnotin $classes -and $cl -cne 'TCH_PIPE'){continue}
            $h=$o.Handle;$template0=$templates[$h];$layer=[string]$o.Layer.Name
            if(!$template0 -or ![object]::ReferenceEquals($o,$template0.CadObject) -or $layer.Length -gt 512 -or $template0.ReactorsHandles.Count -gt 128 -or $o.Reactors.Count -gt 128){throw 'identity or size'}
            $reactors=[Collections.Generic.List[string]]::new();$linked=[Collections.Generic.List[string]]::new()
            foreach($k in $template0.ReactorsHandles){$reactors.Add($k.ToString('X'))}
            foreach($k in $o.Reactors){$linked.Add($k.Handle.ToString('X'))}
            $reactorBudget+=$reactors.Count+$linked.Count
            if($reactorBudget -gt 80000){throw 'reactor budget'}
            if($cl -ceq 'TCH_PIPE'){
                if($pipes.Count -ge 16000){throw 'pipe budget'}
                $pipes.Add(@($h.ToString('X'),$bid,$layer,[bool]$o.IsInvisible,$reactors,$linked))
                continue
            }
            if (!$map.ContainsKey($h)){throw 'missing handle'};$kind=$gettype.Invoke($obj,@([long]$map[$h]))
            $template=$getunknown.Invoke($obj,@($o.DxfClass))
            if($template.CadObject.Handle -ne $h -or [int]$kind -ne $o.DxfClass.ClassNumber){throw 'object identity mismatch'}
            $or=$fields['_objectReader'].GetValue($obj);$hr=$fields['_handlesReader'].GetValue($obj);$tr=$fields['_textReader'].GetValue($obj);$i=$fields['_objectInitialPos'].GetValue($obj);$sz=$fields['_size'].GetValue($obj);$ofs=$fields['_handleSectionOffset'].GetValue($obj);$begin=$or.PositionInBits();$hp=$hr.PositionInBits();$tp=$tr.PositionInBits();$end=$i+8*$sz
            if($tp -le $begin -or $tp -gt $ofs){$tp=$ofs}
            $n=$tp-$begin;$hn=$end-$hp;$tn=$ofs-$tp
            if($n -lt 1 -or $n -gt 524288 -or $hn -lt 0 -or $hn -gt 65536 -or $tn -lt 0 -or $tn -gt 524288 -or $hp -lt $ofs -or $ofs -le 0){throw "range $version $cl $h $i $begin $tp $ofs $hp $end"}
            $tot+=$n+$hn+$tn;if($tot -gt 160000000 -or $items.Count -ge 16000){throw 'payload limit'}
            $dev=[Convert]::ToBase64String($or.ReadBytes([int][Math]::Ceiling($n/8)));$link='';$text=''
            if($hn -ge 8){$link=[Convert]::ToBase64String($hr.ReadBytes([int][Math]::Floor($hn/8)))}
            if($tn -ge 1){$text=[Convert]::ToBase64String($tr.ReadBytes([int][Math]::Ceiling($tn/8)))}
            $items.Add(@($h.ToString('X'),$cl,$layer,$n,$dev,$hn,$link,$tn,$text,$bid,[bool]$o.IsInvisible,$reactors,$linked))
        }
    }
    $stream.Position=0
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'input changed'}
    @{sha256=$hash;version=$version;units=$doc.Header.InsUnits.ToString();top=$doc.Entities.Count;model=$doc.ModelSpace.Handle.ToString('X');total=$budget;items=$items;pipes=$pipes} |ConvertTo-Json -Depth 8 -Compress -WarningAction Stop
}finally{if($null -ne $r){$r.Dispose()};$stream.Dispose()}
