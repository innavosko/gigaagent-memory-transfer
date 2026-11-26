"""Build the standalone GigaAgent memory transfer export skill."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from portable_memory import __version__

SKILL_NAME = 'gigaagent-memory-transfer'
ENTRY = 'from portable_memory.cli import main\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'


def build(output=None):
    output = Path(output) if output else ROOT / 'dist'
    skill = ROOT / 'skills' / SKILL_NAME
    output.mkdir(parents=True, exist_ok=True)
    scripts = skill / 'scripts'
    runtime = scripts / 'portable_memory'
    runtime.mkdir(parents=True, exist_ok=True)
    (scripts / 'memory_tool.py').write_text(ENTRY, encoding='utf-8', newline='\n')
    core = {file.name: file.read_bytes().replace(b'\r\n', b'\n') for file in (ROOT / 'portable_memory').glob('*.py')}
    for name, content in core.items():
        (runtime / name).write_bytes(content)
    files = {file.relative_to(skill).as_posix(): file.read_bytes()
             for file in skill.rglob('*') if file.is_file()
             and '__pycache__' not in file.parts and file.suffix not in {'.pyc', '.zip'}}
    files = {name: content.replace(b'\r\n', b'\n') if Path(name).suffix in {'.py', '.md', '.json', '.yaml', '.yml', '.txt'} else content
             for name, content in files.items()}
    if 'SKILL.md' not in files or 'assets/import-instruction.md' not in files:
        raise ValueError('The exporter and the GigaAgent import instruction are both required.')
    if set(file.name for file in runtime.glob('*.py')) != set(core):
        raise ValueError('Unexpected stale runtime files; inspect the source skill before building.')
    target = output / (SKILL_NAME + '.zip')
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(SKILL_NAME + '/' + name, date_time=(2026, 11, 26, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        assert all(archive.read(SKILL_NAME + '/' + name) == content for name, content in files.items())
    report = {'version': __version__, 'artifacts': [target.name], 'files': len(files),
              'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
              'recipients': ['gigaagent', 'gigaagent_pro'],
              'independent_export_skill': True, 'separate_import_skill_included': False}
    (output / 'build-report.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8', newline='\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out')
    args = parser.parse_args()
    print(json.dumps(build(args.out), indent=2))
