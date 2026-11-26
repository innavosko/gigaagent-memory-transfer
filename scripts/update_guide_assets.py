"""Embed the built exporter and current import instruction in the standalone guide."""
from pathlib import Path
import argparse
import base64
import hashlib
import io
import json
import re
import zipfile

ROOT = Path(__file__).resolve().parents[1]
def update(guide, bundle, instruction):
    bundle_data = bundle.read_bytes()
    with zipfile.ZipFile(io.BytesIO(bundle_data)) as archive:
        names = archive.namelist()
        if archive.testzip() is not None:
            raise ValueError('The installer archive is corrupt')
        if 'gigaagent-memory-transfer/SKILL.md' not in names:
            raise ValueError('Expected the standalone gigaagent-memory-transfer installer')
        if any('memory-import.zip' in name for name in names):
            raise ValueError('The Giga-only exporter must not contain an importer installer')
    instruction_data = instruction.read_bytes()
    if not instruction_data.strip():
        raise ValueError('Import instruction is empty')
    text = guide.read_bytes().decode('utf-8')
    existing_match = re.search(r'const ASSETS\s*=\s*(\{.*?\});', text, re.S)
    if existing_match is None:
        raise ValueError('Guide must have an ASSETS declaration')
    existing = json.loads(existing_match.group(1))
    payloads = {
        'exporter': ('gigaagent-memory-transfer.zip', 'application/zip', bundle_data),
        'instruction': ('import-instruction.md', 'text/markdown;charset=utf-8', instruction_data),
    }
    # Keep V4's existing reference text intact; it has no download button.
    # The obsolete importer installer is intentionally not carried forward.
    if 'source' in existing:
        source = existing['source']
        payloads['source'] = (source['name'], source['type'],
                              base64.b64decode(source['data'], validate=True))
    assets = {key: {'name': name, 'type': mime, 'data': base64.b64encode(data).decode('ascii')}
              for key, (name, mime, data) in payloads.items()}
    updated, count = re.subn(r'const ASSETS\s*=\s*\{.*?\};',
                            lambda _: 'const ASSETS = '+json.dumps(assets, ensure_ascii=False, separators=(',', ':'))+';',
                            text, count=1, flags=re.S)
    if count != 1:
        raise ValueError('Guide must have one ASSETS declaration')
    guide.write_bytes(updated.encode('utf-8'))
    decoded = json.loads(re.search(r'const ASSETS\s*=\s*(\{.*?\});', guide.read_bytes().decode('utf-8'), re.S).group(1))
    for key, (_, _, data) in payloads.items():
        if base64.b64decode(decoded[key]['data'], validate=True) != data:
            raise ValueError('Embedded payload does not match its source: '+key)
    return {key: {'name': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
            for key, (name, _, data) in payloads.items()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guide', type=Path, default=ROOT/'docs/guide.html')
    parser.add_argument('--bundle', type=Path, default=ROOT/'dist/gigaagent-memory-transfer.zip')
    parser.add_argument('--instruction', type=Path, default=ROOT/'skills/gigaagent-memory-transfer/assets/import-instruction.md')
    args = parser.parse_args()
    print(json.dumps(update(args.guide, args.bundle, args.instruction), ensure_ascii=True, indent=2))
