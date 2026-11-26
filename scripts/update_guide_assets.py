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
SOURCE = """# Перенос в ГигаАгент

Получатели: ГигаАгент и ГигаАгент Про (Ouroboros).

1. Передайте полный gigaagent-memory-transfer.zip агенту-отправителю и попросите начать экспорт.
2. Сверьте источники, выберите профиль, правила, полезные работы, навыки и нужные архивы. При нескольких источниках один ведущий агент объединяет их.
3. Агент извлекает важное только из доступных бесед. Полную историю ChatGPT или Claude нужно отдельно запросить и скачать заранее, пока доступ к аккаунту ещё есть — до возможной блокировки или удаления.
4. Согласуйте место сохранения; Obsidian необязателен.
5. Проверьте общий профиль. Отправитель разделяет смешанные записи и объединяет синонимичные факты с одинаковой областью действия до проверки лимитов. Даты, условия, правила проектов и происхождение должны сохраниться.
6. Для ГигаАгента получите два отдельных файла: client-memory-export.md и import-instruction.md, а рядом — сообщение запуска. Прикрепите только эти два MD. Отдельный NEXT_STEPS.md не нужен.
7. Полный ZIP выбранных данных сохраните себе или передайте в ГигаАгент Про. В Ouroboros откройте Skills → Amberkeep: carry memory (в каталоге — Amberkeep), установите и включите навык, приложите полный пакет и запросите импорт. Этот маршрут ещё не проверен в реальном аккаунте.
8. Принимающий агент должен сравнить сведения с текущей памятью, сохранить доступное и подтвердить результат повторным чтением. Чтение файла не равно сохранению памяти.

Лимиты обычного ГигаАгента: факт до 500 символов с необходимыми добавлениями и завершающим переводом строки; описание до 200. Категории: user 20, feedback 30, project 100, reference 40 — с учётом уже занятой памяти. Knowledge до 1000 символов допускается только при предусмотренном инструментом подтверждении проверенной процедуры; пересказ чужой процедуры такого подтверждения не даёт.

Исключение записи из профиля не очищает исходный архив. Проверяйте выбранные оригиналы отдельно.

Экспорт ChatGPT: https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data
Экспорт Claude: https://support.claude.com/en/articles/9450526-export-your-claude-data
"""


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
    payloads = {
        'exporter': ('gigaagent-memory-transfer.zip', 'application/zip', bundle_data),
        'instruction': ('import-instruction.md', 'text/markdown;charset=utf-8', instruction_data),
        'source': ('Инструкция Перенос в ГигаАгент.md', 'text/markdown;charset=utf-8', SOURCE.encode('utf-8')),
    }
    assets = {key: {'name': name, 'type': mime, 'data': base64.b64encode(data).decode('ascii')}
              for key, (name, mime, data) in payloads.items()}
    text = guide.read_text(encoding='utf-8')
    updated, count = re.subn(r'const ASSETS\s*=\s*\{.*?\};',
                            lambda _: 'const ASSETS = '+json.dumps(assets, ensure_ascii=False, separators=(',', ':'))+';',
                            text, count=1, flags=re.S)
    if count != 1:
        raise ValueError('Guide must have one ASSETS declaration')
    guide.write_text(updated, encoding='utf-8', newline='\n')
    decoded = json.loads(re.search(r'const ASSETS\s*=\s*(\{.*?\});', guide.read_text(encoding='utf-8'), re.S).group(1))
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
