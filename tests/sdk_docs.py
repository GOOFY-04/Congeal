"""Exercise SDK notice staging in an isolated tree without building the SDK."""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def verify_links(root, document):
    text = (root / document).read_text(encoding='utf-8-sig')
    for href in re.findall(r'\]\(([^)]+)\)', text):
        if href.startswith('https://'):
            continue
        path, _, anchor = href.partition('#')
        dest = (root / document).parent.joinpath(path).resolve()
        if not dest.is_relative_to(root.resolve()) or not dest.exists():
            raise ValueError(f'{document} has a missing or external path: {href}')
        if anchor:
            headings = re.findall(r'^#+ (.*)$', dest.read_text(encoding='utf-8-sig'), re.M)
            if anchor not in [s.lower().replace(' ', '-') for s in headings]:
                raise ValueError(f'{document} has a missing section: {href}')


def main():
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        raise RuntimeError('PowerShell required')
    stage = Path('tools/stage_sdk_docs.ps1')
    files = [Path('LICENSE'), Path('THIRD_PARTY.md'), Path('Cargo.lock'), Path('docs/SDK.md')]
    files += [p.relative_to(ROOT) for p in (ROOT / 'licenses').iterdir() if p.is_file()]
    files += [p.relative_to(ROOT) for p in (ROOT / 'docs/media').glob('*-LICENSE.txt')]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        sdk = repo / 'dist'
        for rel in [stage, *files]:
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, repo / rel)
        shutil.copytree(ROOT / 'examples', sdk / 'examples')
        subprocess.run([shell, '-NoProfile', '-NonInteractive', '-File', str(repo / stage)],
                       cwd=repo, check=True)
        for rel in files:
            if (sdk / rel).read_bytes() != (ROOT / rel).read_bytes():
                raise ValueError(f'Changed SDK notice or source file: {rel}')
        for doc in ('README.md', 'THIRD_PARTY.md', 'docs/SDK.md'):
            verify_links(sdk, doc)
        print(f'SDK documentation OK, {len(files)} files match the source tree')


if __name__ == '__main__':
    main()
