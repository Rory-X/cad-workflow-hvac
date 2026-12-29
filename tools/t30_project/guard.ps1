param([Parameter(Mandatory)][string]$Drawing,[Parameter(Mandatory)][ValidatePattern('^[a-f0-9]{64}$')][string]$Fingerprint)
$ErrorActionPreference='Stop'
$abs=[IO.Path]::GetFullPath($Drawing)
$workflowRoot = [IO.Directory]::GetParent($PSScriptRoot).Parent.FullName
if($Drawing.Replace('/','\') -ne $abs -or -not $abs.EndsWith('.dwg',[StringComparison]::OrdinalIgnoreCase) -or $abs.Substring(2).Contains(':') -or -not (@("$workflowRoot\inbox\","$workflowRoot\runs\","$workflowRoot\projects\SampleProject\","$workflowRoot\validation\t30_h13\20261213-verified\DWG\") | Where-Object {$abs.StartsWith($_,[StringComparison]::OrdinalIgnoreCase)})){throw 'unsupported path'}
$item=Get-Item -LiteralPath $abs
if($item.Length -gt 64MB -or $item.Length -lt 64){throw 'file size'}
while($item){if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'junction'};if($item.PSIsContainer){$item=$item.Parent}else{$item=$item.Directory}}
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
    if($doc.Header.Version.ToString() -ne 'AC1032' -or $doc.Header.InsUnits.ToString() -ne 'Millimeters'){throw 'unqualified'}
    $a=[ACadSharp.IO.DwgReader].Assembly;$flags=[Reflection.BindingFlags]'Public,NonPublic,Instance,DeclaredOnly';$r=$reader;$rt=$r.GetType()
    $map=$rt.GetMethod('readHandles',$flags).Invoke($r,$null);$sec=$rt.GetMethod('getSectionStream',$flags).Invoke($r,@('AcDb:AcDbObjects'));$version=$doc.Header.Version.ToString()
    if ($version -notin @('AC1015','AC1018','AC1021','AC1032')){throw 'unsupported DWG layout'}
    if($null -eq $sec){
        $handler=$a.GetTypes()|Where-Object Name -eq 'DwgStreamReaderBase';$factory=$handler.GetMethod('GetStreamHandler',[Reflection.BindingFlags]'Static,Public,NonPublic');$stream.Position=0
        $sec=$factory.Invoke($null,@($doc.Header.Version,$stream,$rt.BaseType.GetField('_encoding',$flags).GetValue($r),$false))
    }
    $t=$a.GetType('ACadSharp.IO.DWG.DwgObjectReader');$queue=[Collections.Generic.Queue[uint64]]::new();$b=$rt.GetField('_builder',$flags).GetValue($r);$obj=$t.GetConstructors($flags)[0].Invoke(@($doc.Header.Version,$b,$sec,$queue,$map,$doc.Classes));
    $gettype=$t.GetMethod('getEntityType',$flags);$getunknown=$t.GetMethod('readUnknownEntity',$flags);$fields=@{};foreach($fi in $t.GetFields($flags)){$fields[$fi.Name]=$fi}
    $signatures=[Collections.Generic.Dictionary[string,string]]::new();$budget=0
    $attrs=[Collections.Generic.List[object]]::new()
    $refs=0;$embedded=0;$nested=0;$objs=0;$unknown=0;$native=0;$outside=0;$proxy=0;$blocks=[Collections.Generic.List[object]]::new()
    foreach($l in $doc.Layers){$attrs.Add(@([string]$l.Name,[int]$l.Flags,[bool]$l.IsOn))}
    foreach($b in $doc.BlockRecords){
        $xref=([bool]([int]$b.Flags -band 60) -or ![string]::IsNullOrEmpty($b.BlockEntity.XRefPath) -or $b.IsUnloaded)
        if($xref){$refs++}
        $model=$b.Handle -eq $doc.ModelSpace.Handle
        $blocks.Add(@($b.Handle.ToString('X'),[string]$b.Name,[int]$b.Flags,$b.Entities.Count))
        foreach($o in $b.Entities){
            $objs++;if($objs -gt 400000){throw 'too many records'}
            $h=$o.Handle
            if(!$map.ContainsKey($h)){throw 'missing handle'}
            $offset=[long]$map[$h];$kind=$gettype.Invoke($obj,@($offset))
            $br=$fields['_objectReader'].GetValue($obj);$i=$fields['_objectInitialPos'].GetValue($obj);$sz=$fields['_size'].GetValue($obj);$ho=$fields['_handleSectionOffset'].GetValue($obj)
            $budget+=$sz
            if(($i % 8) -ne 0 -or $i/8 -lt $offset -or $i/8 -gt ($offset+20) -or $sz -lt 1 -or $sz -gt 8388608 -or $budget -gt 268435456 -or $ho -lt $i -or $ho -gt ($i+8*$sz)){throw 'entity bounds'}
            [void]$br.SetPositionInBits($i);$raw=$br.ReadBytes([int]$sz)
            if ($raw.Length -ne $sz){throw 'short entity'}
            $token=$b.Handle.ToString('X')+':'+([int]$kind)+':'+($ho-$i)+':'+[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($raw)).ToLowerInvariant()
            $signatures.Add($h.ToString('X'),$token)
            $type=$o.GetType().Name
            if($type -eq 'UnknownEntity'){$type=[string]$o.DxfClass.DxfName;if(!$type -or !$type.StartsWith('TCH_')){$type='UnknownEntity'}}
            if($type.StartsWith('TCH_')){if($model){$native++}else{$nested++}}
            elseif($type -match 'PROXY|UnknownEntity'){$proxy++}
            elseif($type -match 'OLE|WipeoutImage|RasterImage|Underlay|ExternalReference|Dgn|Pdf|Dwf|PointCloud'){$embedded++}
            elseif($model -and $type -notin @('Line','Circle','Arc','LwPolyline','Insert','TextEntity','MText')){$unknown++}
        }
    }
    foreach($key in $doc.RootDictionary.EntryNames){if($key -match 'VBA|VBA_PROJECT|DATALINK|EXTERNALREFERENCE'){$outside++}}
    $images=@($doc.ImageDefinitions | Where-Object { $_ -ne $null }).Count
    $pdf=@($doc.PdfDefinitions | Where-Object { $_ -ne $null }).Count
    $stream.Position=0
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)).ToLowerInvariant() -cne $hash){throw 'read changed'}
    @{sha256=$hash;top=$doc.Entities.Count;version=[string]$doc.Header.Version;units=[string]$doc.Header.InsUnits;native=$native;uncovered_top=$unknown;external_blocks=$refs;other_proxy=$proxy;external_content=$embedded;external_dictionary=$outside;image_definitions=$images;pdf_definitions=$pdf;off_model_native=$nested;layers=$attrs;blocks=$blocks;total_scanned=$objs;signatures=$signatures} |ConvertTo-Json -Depth 7 -Compress -WarningAction Stop
} finally {if($null -ne $reader){$reader.Dispose()};$stream.Dispose()}
