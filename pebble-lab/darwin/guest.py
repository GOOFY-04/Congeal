"""Retarget only the self-contained integer entry points in Swift-generated LLVM IR.
The Windows SDK has no Darwin Foundation or Swift overlay. Never retarget these.
"""
from pathlib import Path
import re,plistlib
s=Path('build/Guest.ll').read_text()
funcs=[t for t in re.findall(r'^define .*?^\}',s,re.M|re.S)
       if any(key in t.splitlines()[0] for key in ('pebble_', 'FTm"', 'Tf4nd_n"'))]
assert len(funcs)==11 and all('x86' not in t for t in funcs)
code='\n'.join(funcs).replace('dllexport ','').replace('linkonce_odr hidden ','internal ').replace(' comdat {',' {')
code=re.sub(r' #\d+','',code)
code='''target triple = "arm64-apple-macosx14.0.0"
%Ts6UInt32V = type <{ i32 }>
declare i32 @llvm.fshl.i32(i32, i32, i32)
'''+code
# Keep the translator probe separate from all original gameplay sources.
from encode_ir import encode
harness=Path('darwin/harness.ll').read_text()+'\n'+encode()
Path('build/PebbleArm.ll').write_text(code+'\n'+harness)
out=Path('build/PebbleProbe.app/Contents')
(out/'MacOS').mkdir(exist_ok=True,parents=True)
(out/'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='PebbleProbe',CFBundleIdentifier='local.reversemolten.smoketest',CFBundlePackageType='APPL')))
print('Retargeting',len(funcs),'Swift-generated integer functions to macOS arm64')
