"""Restore hash-pinned public-only LEAN migration snapshot; never starts trading."""
import argparse, hashlib, json, tempfile, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def sha(b): return hashlib.sha256(b).hexdigest()
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--out',type=Path,required=True)
    args=ap.parse_args()
    out=args.out.resolve()
    if out.exists(): raise FileExistsError(out)
    meta=json.loads((ROOT/'archive_parts.json').read_text())
    member_sha=json.loads((ROOT/'source_sha256.json').read_text())
    with tempfile.TemporaryDirectory() as td:
        archive=Path(td)/meta['archive']
        total=hashlib.sha256()
        with archive.open('wb') as f:
            for i,part in enumerate(meta['parts']):
                name=part['name']
                if part['part']!=i or name!=f"{meta['archive']}.part{i:03}": raise ValueError('Invalid part order')
                b=(ROOT/'parts'/name).read_bytes()
                if len(b)!=part['bytes'] or sha(b)!=part['sha256']: raise ValueError('Part mismatch: '+name)
                total.update(b);f.write(b)
        if archive.stat().st_size!=meta['bytes'] or total.hexdigest()!=meta['sha256']: raise ValueError('Archive mismatch')
        with zipfile.ZipFile(archive) as z:
            names=z.namelist()
            if len(names)!=len(set(names)) or set(names)!=set(member_sha): raise ValueError('Archive member mismatch')
            for n in names:
                p=(out/n).resolve()
                if not p.is_relative_to(out) or sha(z.read(n))!=member_sha[n]: raise ValueError('Member mismatch: '+n)
            out.mkdir(parents=True)
            for n in names:
                p=out/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(z.read(n))
    print(f'Restored {len(member_sha)} verified source and fixture files: {out}')
if __name__=='__main__': main()
