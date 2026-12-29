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
$stream=[IO.File]::Open($Drawing,'Open','Read','Read');$reader=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
    if($hash -cne $Fingerprint){throw 'fingerprint'}
    $stream.Position=0;$reader=[ACadSharp.IO.DwgReader]::new($stream);$reader.Configuration.KeepUnknownEntities=$true;$doc=$reader.Read()
    if($doc.Entities.Count -gt 150000 -or $doc.BlockRecords.Count -gt 15000){throw 'file budget'}
    $version=$doc.Header.Version.ToString()
    if($version -notin 'AC1015','AC1018','AC1021','AC1032'){throw 'layout'}
    $flags=[Reflection.BindingFlags]'Public,NonPublic,Instance,DeclaredOnly'
    $b=$reader.GetType().GetField('_builder',$flags).GetValue($reader)
    $templates=$b.GetType().BaseType.GetField('templatesMap',$flags).GetValue($b)
    if(!$templates -or $templates.Count -gt 500000){throw 'template budget'}
    $rows=[Collections.Generic.List[object]]::new();$edges=0;$all=0;$chars=0
    # Include top-level incoming references even if the source is not an HVAC object.
    # ReactorsHandles is a SET. Compare with resolved objects; do not infer raw multiplicity.
    foreach($o in $doc.Entities){
        $all++;$h=$o.Handle;$t=$templates[$h];$cl=$o.GetType().Name
        if($cl -eq 'UnknownEntity'){$cl=[string]$o.DxfClass.DxfName}
        if(!$t -or ![object]::ReferenceEquals($t.CadObject,$o)){throw 'unmatched model handle'}
        if(!$t.ReactorsHandles.Count -and !$o.Reactors.Count -and $cl -cnotin 'TCH_DBHVACDUCT','TCH_HVACDIMENSION'){continue}
        if($t.ReactorsHandles.Count -gt 256 -or $o.Reactors.Count -gt 256){throw 'reactor budget'}
        $raw=[Collections.Generic.List[string]]::new();$peers=[Collections.Generic.List[object]]::new()
        foreach($k in $t.ReactorsHandles){$raw.Add($k.ToString('X'))}
        foreach($p in $o.Reactors){
            if(!$p){throw 'null resolver'}
            $name=$p.GetType().Name;if($name -eq 'UnknownEntity'){$name=[string]$p.DxfClass.DxfName}
            if(!$name -or $name.Length -gt 256){throw 'peer type'}
            $chars+=$name.Length;$peers.Add(@($p.Handle.ToString('X'),$name))
        }
        $edges+=$raw.Count+$peers.Count;$layer=[string]$o.Layer.Name;$chars+=$layer.Length+$cl.Length
        if($edges -gt 80000 -or $rows.Count -ge 25000 -or $chars -gt 3000000 -or !$cl -or !$layer -or $cl.Length -gt 256 -or $layer.Length -gt 512){throw 'record budget'}
        $rows.Add(@($h.ToString('X'),$cl,$layer,[int]$o.Layer.Flags,[bool]$o.Layer.IsOn,[bool]$o.Layer.PlotFlag,$raw,$peers))
    }
    if($all -ne $doc.Entities.Count){throw 'top count'}
    $stream.Position=0
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'input changed'}
    @{sha256=$hash;version=$version;units=$doc.Header.InsUnits.ToString();top=$all;items=$rows} |ConvertTo-Json -Depth 7 -Compress -WarningAction Stop
}finally{if($null -ne $reader){$reader.Dispose()};$stream.Dispose()}
