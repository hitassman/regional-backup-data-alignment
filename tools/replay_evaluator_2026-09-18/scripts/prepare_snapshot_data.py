"""Restore the versioned input archive, verifying every byte against its manifest."""
from pathlib import Path
import hashlib
import json
import zipfile


def ensure_snapshot_data(root=None):
    root = Path(root or Path(__file__).resolve().parents[1]).resolve()
    manifest = json.loads((root/'portable_manifest.json').read_bytes())
    inputs = {name:digest for name,digest in manifest['files'].items()
              if name.replace('\\','/').startswith(('data/','cooperation_final_extract/'))}
    if not inputs:
        raise ValueError('Snapshot input manifest is empty')
    missing = []
    for name,digest in inputs.items():
        path = (root/name).resolve()
        if not path.is_relative_to(root):
            raise ValueError('Invalid snapshot path')
        if path.exists():
            if hashlib.sha256(path.read_bytes()).hexdigest()!=digest:
                raise ValueError('Snapshot input changed: '+name)
        else:
            missing.append((name,path,digest))
    if missing:
        with zipfile.ZipFile(root/'input_snapshot.zip') as archive:
            for name,path,digest in missing:
                content = archive.read(name.replace('\\','/'))
                if hashlib.sha256(content).hexdigest()!=digest:
                    raise ValueError('Invalid archived input: '+name)
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(content)


if __name__=='__main__':
    ensure_snapshot_data()
    print('Snapshot data verified and ready.')
