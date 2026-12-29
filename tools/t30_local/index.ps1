param([Parameter(Mandatory)][string]$Drawing)
# Emits only data. Never writes, executes input, initializes AutoCAD or loads third-party files from DWG folders.
$ErrorActionPreference='Stop';[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
[Threading.Thread]::CurrentThread.CurrentCulture=[Globalization.CultureInfo]::InvariantCulture
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
$dll=Join-Path $workflowRoot 'bin\ACadSharp.dll'
$expected='35DD60D4F18AC6EEDF5CAF70E279EC572B34548993AAF2B50C8A2BDEAA4EF1F5'
$lib=[IO.File]::Open($dll,'Open','Read','Read')
try {
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($lib)) -ne $expected){throw 'reader'}
    [Text.Encoding]::RegisterProvider([Text.CodePagesEncodingProvider]::Instance)
    [void][Reflection.Assembly]::LoadFrom($dll)
} finally {$lib.Dispose()}
$stream=[IO.File]::Open($Drawing,'Open','Read','ReadWrite'); $reader=$null
try {
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant()
    $stream.Position=0;$reader=[ACadSharp.IO.DwgReader]::new($stream);$reader.Configuration.KeepUnknownEntities=$true;$doc=$reader.Read()
    if($doc.Entities.Count -gt 150000){throw 'model too large'}
    $items=[Collections.Generic.List[object]]::new();$native=0;$chars=0
    foreach($o in $doc.Entities){
        $h=$o.Handle.ToString('X'); $l=[string]$o.Layer.Name;$cl=$o.GetType().Name;$x=$null;$p=$null;$v=$null;$attr=$null
        if($cl -eq 'UnknownEntity'){$cl=[string]$o.DxfClass.DxfName;if(!$cl){$cl='UnknownEntity'}}
        if($cl.StartsWith('TCH_')){$native++}
        switch($cl){
            'TextEntity' {
                $p=$o.InsertPoint; $v=[string]$o.Value
                $attr=@([string]$o.HorizontalAlignment,[string]$o.VerticalAlignment,[string]$o.Style.Name,$o.Height,$o.Rotation,$o.WidthFactor)
                if([string]$o.HorizontalAlignment -ne 'Left' -or [string]$o.VerticalAlignment -ne 'Baseline'){$p=$o.AlignmentPoint}
            }
            'MText' {$p=$o.InsertPoint;$v=[string]$o.Value;$attr=@($o.Height,$o.Rotation,[string]$o.Style.Name)}
            'Line' {$p=$o.StartPoint;$x=$o.EndPoint}
            'Insert' {$p=$o.InsertPoint; $attr=@([string]$o.Block.Name,$o.Rotation,$o.XScale,$o.YScale,$o.ZScale)}
            'Circle' {$p=$o.Center;$attr=@($o.Radius)}
            'Arc' {$p=$o.Center;$attr=@($o.Radius,$o.StartAngle,$o.EndAngle)}
            'LwPolyline' {
                $b=[Text.StringBuilder]::new();foreach($z in $o.Vertices){[void]$b.Append(('{0:R},{1:R},{2:R};' -f $z.Location.X,$z.Location.Y,$z.Bulge))}
                $attr=@($o.Vertices.Count,$o.Elevation,[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($b.ToString()))))
            }
        }
        if($null -ne $p){$p=@($p.X,$p.Y,$p.Z)}
        if($null -ne $x){$x=@($x.X,$x.Y,$x.Z)}
        if($null -ne $v){$chars+=$v.Length;if($v.Length -gt 32768 -or $chars -gt 3000000){throw 'text limit'}}
        $items.Add(@($h,$cl,$l,$p,$x,$v,$attr,[int]$o.Color.Index))
    }
    if($items.Count -ne $doc.Entities.Count){throw 'invalid count'}
    @{sha256=$hash;units=[string]$doc.Header.InsUnits;native=$native;total=$items.Count;items=$items;layouts=@($doc.Layouts|ForEach-Object {$_.Name}|Sort-Object)}|ConvertTo-Json -Depth 7 -Compress -WarningAction Stop
} finally {if($null -ne $reader){$reader.Dispose()};$stream.Dispose()}
