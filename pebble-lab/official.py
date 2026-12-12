from pathlib import Path
from zipfile import ZipFile
import hashlib,json,subprocess
rev='2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109'
repo='thebriangao/pebble'
archive=Path('build/official.zip')
manifest=Path('input/orig-manifest.json')
for p,url in [(manifest,f'https://api.github.com/repos/{repo}/git/trees/{rev}?recursive=1'),(archive,f'https://codeload.github.com/{repo}/zip/{rev}')]:
    p.parent.mkdir(exist_ok=True,parents=True)
    if not p.exists():subprocess.run(['curl.exe','--fail','--location','--silent','--show-error','--retry','2',url,'-o',str(p)],check=True)
tree=json.loads(manifest.read_text(encoding='utf-8-sig'))
assert tree['sha']==rev and not tree['truncated']
n=0
with ZipFile(archive) as z:
    for f in tree['tree']:
        p=f['path']
        if f['type']!='blob' or not(p.startswith(('Sources/','goldens/')) or p in ('Package.swift','LICENSE','ARCHITECTURE.md','README.md','CHANGELOG.md','pebble')):continue
        assert not(p.startswith('/') or '..' in p or '\\' in p or ':' in p)
        data=z.read('pebble-'+rev+'/'+p)
        assert hashlib.sha1(('blob %d'%len(data)).encode()+bytes([0])+data).hexdigest()==f['sha'],p
        t=Path('input/official')/p
        t.parent.mkdir(exist_ok=True,parents=True)
        if not t.exists():t.write_bytes(data)
        if t.read_bytes()!=data:raise SystemExit('modified original: '+p)
        n+=1
print(repo,rev,n,'files verified, including all frozen goldens')
