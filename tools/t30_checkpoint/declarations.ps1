param([string]$InspectHvac, [string]$ExpectedHash)
# Fixed metadata only. No COM instance, installer or registry write. stdout for use in isolated checks.
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
public static class T30StaticContract {
 [DllImport("oleaut32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, PreserveSig=true)]
 private static extern int LoadTypeLibEx(string path,int regkind,[MarshalAs(UnmanagedType.Interface)]out ITypeLib lib);
 static string TypeOf(TYPEDESC d, int depth=0) {
   var v=(VarEnum)d.vt;
   if (v!=VarEnum.VT_PTR && v!=VarEnum.VT_SAFEARRAY) return v.ToString();
   if(d.lpValue==IntPtr.Zero || depth>3)throw new Exception("invalid type");
   return v.ToString()+"("+TypeOf(Marshal.PtrToStructure<TYPEDESC>(d.lpValue),depth+1)+")";
 }
 public static List<object> Describe(string path, bool inventory) {
   ITypeLib lib; const int REGKIND_NONE=2;
   int hr=LoadTypeLibEx(path,REGKIND_NONE,out lib); if(hr!=0)Marshal.ThrowExceptionForHR(hr);
   var res=new List<object>();
   var selected=new HashSet<string>(StringComparer.OrdinalIgnoreCase){"IHvacFittingEntity","IHvacDuctEntity","IHvacEquipmentEntity","IHvacDimensionEntity","IAcadText","IComPipe","IComPipeFitting"};
   var names=new HashSet<string>(StringComparer.OrdinalIgnoreCase){"Hvac_R2","Hvac_R3","Hvac_R5","Hvac_R7","Hvac_R9","Hvac_R27","Hvac_R28","Hvac_S1","Hvac_S5","Hvac_Pt0","Hvac_Pt1","Hvac_Pt2","Hvac_Pt3","Hvac_Pt6","Hvac_Pt7","Hvac_Start","Hvac_End","Hvac_Runtime","TextString","DNDiameter","SElevation","EElevation","FlowDir","StartPoint","EndPoint","GetBoundingBox","Move"};
   try {
     string libname,tn,info,help;int id;lib.GetDocumentation(-1,out libname,out info,out id,out help);
     int cnt=lib.GetTypeInfoCount();if(cnt<1||cnt>2000)throw new Exception("size");
     for(int i=0;i<cnt;i++){
      lib.GetDocumentation(i,out tn,out info,out id,out help); if(!selected.Contains(tn))continue;
      ITypeInfo ti;lib.GetTypeInfo(i,out ti);IntPtr ap=IntPtr.Zero;
      try{
       ti.GetTypeAttr(out ap);var ta=Marshal.PtrToStructure<TYPEATTR>(ap);if(ta.cFuncs<0||ta.cFuncs>2048)throw new Exception("size");
       var props=new List<object>();
       for(int j=0;j<ta.cFuncs;j++){
        IntPtr fp=IntPtr.Zero;
        try{
         ti.GetFuncDesc(j,out fp); var f=Marshal.PtrToStructure<FUNCDESC>(fp);
         string[] ns=new string[1];int got;ti.GetNames(f.memid,ns,1,out got);
         if (got!=1||(!names.Contains(ns[0]) && !inventory))continue;
         if(f.cParams<0||f.cParams>16)throw new Exception("parameter count");
         var ps=new List<object>();
         for(int k=0;k<f.cParams;k++){
          var arg=Marshal.PtrToStructure<ELEMDESC>(IntPtr.Add(f.lprgelemdescParam,k*Marshal.SizeOf<ELEMDESC>()));
          ps.Add(new {type=TypeOf(arg.tdesc), flags=(int)arg.desc.paramdesc.wParamFlags});
         }
         props.Add(new {name=ns[0],dispid=f.memid,invoke=f.invkind.ToString(),parameters=ps,optional=f.cParamsOpt,returns=TypeOf(f.elemdescFunc.tdesc),flags=(int)f.wFuncFlags});
        }finally{if(fp!=IntPtr.Zero)ti.ReleaseFuncDesc(fp);}
       }
       res.Add(new {lib=libname,name=tn,guid=ta.guid.ToString(),kind=ta.typekind.ToString(),members=props});
      }finally{if(ap!=IntPtr.Zero)ti.ReleaseTypeAttr(ap);Marshal.ReleaseComObject(ti);}
     }
   }finally{Marshal.ReleaseComObject(lib);}return res;
 }
}
"@
$pins=[ordered]@{
([IO.Path]::Combine([string]$env:T30_INSTALL_ROOT,'sys24x64','tch10_PipeBaseCom24.dll'))='992BF61E7BD1A35B93C377C481F8A2DF5943E2732E4887DF393065FD67C19FC1';
'C:/Program Files/Common Files/Autodesk Shared/acax24chs.tlb'='B7A25740106ADAC600E43570675AA9CAC8A971768792B0365A2FACB653A77872';
'C:/Program Files/Common Files/Autodesk Shared/axdb24chs.tlb'='37CA7EB74DB3D191F71B026EDE1C1ABBB5721984EBC0B048B621B090D8EDCEEE'}
if($InspectHvac){
  if($InspectHvac -notmatch '^[a-zA-Z]:\\.+\\sys(24|25)x64\\tch10_PipeBaseCom\1\.dll$' -or $ExpectedHash -cnotmatch '^[0-9a-f]{64}$'){throw 'unsupported inspection'}
  # Inventory only, never substitute this runtime digest for the legacy release pins.
  $pins=[ordered]@{$InspectHvac=$ExpectedHash.ToUpperInvariant()}
}elseif(!$env:T30_INSTALL_ROOT){throw 'T30_INSTALL_ROOT required for legacy contract'}
$result=[ordered]@{}
foreach($p in $pins.Keys){
  $f=Get-Item -LiteralPath $p
  while($f){ if($f.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'reparse point'}; if($f -is [IO.DirectoryInfo]){$f=$f.Parent}else{$f=$f.Directory} }
  $s=[IO.File]::Open($p,'Open','Read','Read')
  try{
    if([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($s)) -cne $pins[$p]){throw 'unexpected library'}
    $types=[T30StaticContract]::Describe($p,[bool]$InspectHvac)
    $result[[IO.Path]::GetFileName($p)]=[ordered]@{sha256=$pins[$p].ToLowerInvariant();types=$types}
  }finally{$s.Dispose()}
}
$result|ConvertTo-Json -Depth 10 -Compress -WarningAction Stop
