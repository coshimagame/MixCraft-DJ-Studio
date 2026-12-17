"""Build the offline editor and a separate stdlib-only .pyz converter, never a native executable."""
from base64 import b64encode
from pathlib import Path
import zipfile
import io

here = Path(__file__).resolve().parent
root = here.parent
fonts = root / 'assets' / 'fonts'


def read(path):
    return path.read_text(encoding='utf-8')


def build(dest):
    html = read(here / 'index.html')
    css = read(here / 'studio.css')
    font = b64encode((fonts / 'DotGothic16-Regular.ttf').read_bytes()).decode()
    css = css.replace('../assets/fonts/DotGothic16-Regular.ttf', 'data:font/ttf;base64,' + font)
    html = html.replace('<link rel="stylesheet" href="studio.css" />', '<style>' + css + '</style>')
    for name in ('audio.js', 'editor.js', 'io.js'):
        html = html.replace(f'<script src="{name}"></script>', '<script>' + read(here / name) + '</script>')
    html += '\n<!--\n' + read(fonts / 'OFL.txt') + '\n-->\n'
    if 'src="' in html or 'href="studio.css"' in html or 'data:font/ttf' not in html:
        raise ValueError('Editor has external dependencies')
    pyz = io.BytesIO()
    with zipfile.ZipFile(pyz, 'w', zipfile.ZIP_DEFLATED) as package:
        package.write(here / 'convert_dialog.py', '__main__.py')
        for module in ['arrangement_to_live', 'perf_als', 'als_writer', 'live_plan', 'setlist', 'library']:
            package.write(root / (module + '.py'), module + '.py')
    with zipfile.ZipFile(dest, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('MixAble.html', html)
        archive.writestr('MixAble-to-Live.pyz', pyz.getvalue())
        archive.writestr('START.txt', '\ufeff' + read(here / 'README.md'))
        archive.write(fonts / 'OFL.txt', 'OFL.txt')


if __name__ == '__main__':
    build(Path('MixAble-Set-Editor.zip'))
