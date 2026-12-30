"""Apply hash-pinned public-only M2536 update to exact M2535 restoration; never starts trading."""
import argparse, hashlib, json, tempfile, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def sha(b): return hashlib.sha256(b).hexdigest()
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--root',type=Path,required=True)
    args=ap.parse_args()
    out=args.root.resolve(strict=True)
    if sha((out/'RossLab/functions2535.csv').read_bytes())!='572b01d7fed55cb72f450896d2c103270861388396e0c7ac15939b50feb73b5d': raise ValueError('M2535 ledger hash mismatch')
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
                if p.exists() or not p.is_relative_to(out) or sha(z.read(n))!=member_sha[n]: raise ValueError('Member mismatch: '+n)
            for n in names:
                p=out/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(z.read(n))
    print(f'Applied {len(member_sha)} verified M2536 additions: {out}')
if __name__=='__main__': main()
