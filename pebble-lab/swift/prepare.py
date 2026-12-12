from pathlib import Path
import os,sys
root=Path('input/official/Sources')
dest=Path('build/swift')
dest.mkdir(exist_ok=True,parents=True)
sqlite=Path(os.environ.get('SQLITE_ROOT',str(Path(sys.prefix)/'Library')))
header=sqlite/'include/sqlite3.h'
assert header.is_file()
(dest/'module.modulemap').write_text('module SQLite3 [system] { header "'+header.as_posix()+'" export * }\n')
files=['swift/WinMath.swift']
for src in sorted((root/'PebbleCore').rglob('*.swift'))+[root/'pebsmoke/main.swift']:
    target=dest/src.name
    assert target.as_posix() not in files
    txt=src.read_text(encoding='utf-8').replace('import simd\n','').replace('import PebbleCore\n','')
    target.write_text(txt,encoding='utf-8')
    files.append(target.as_posix())
Path('build/sources.txt').write_text('\n'.join(files)+'\n')
msl=(root/'Pebble/Shaders.swift').read_text(encoding='utf-8').split('"""')[1].strip()
Path('build/Pebble.metal').write_text(msl+'\n',encoding='utf-8')
print(len(files),'Swift sources incl. adaptation; Metal entry points:',msl.count('vertex '),msl.count('fragment '))
