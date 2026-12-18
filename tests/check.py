"""静的検査：公開allowlist、JS構文、SW/アプリ版の整合、CSP、外部参照、手元の個人データ（存在する場合のみ）。"""
from pathlib import Path
import json, re, shutil, struct, subprocess

root = Path(__file__).resolve().parents[1]
pub = root / 'public'
allowed = {'index.html', 'app.css', 'app.js', 'sw.js', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png'}
actual = {str(p.relative_to(pub)) for p in pub.rglob('*') if p.is_file() or p.is_symlink()}
assert actual == allowed, (actual, allowed)
assert not any(p.is_symlink() for p in pub.rglob('*'))

# JS構文：Node（CI）またはmacOSのJavaScriptCore（Safariと同じエンジン）
JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc'
def node_ok():
    try: return subprocess.run(['node', '--version'], capture_output=True).returncode == 0
    except OSError: return False
for name in ('app.js', 'sw.js'):
    f = str(pub / name)
    if node_ok(): subprocess.run(['node', '--check', f], check=True)
    elif Path(JSC).exists(): subprocess.run([JSC, '-e', f'checkSyntax({json.dumps(f)})'], check=True)
    else: raise SystemExit('JS構文検査に使えるnodeまたはjscがありません')

# SWとアプリのキャッシュ名・ファイル一覧の一致
app, sw = (pub / 'app.js').read_text(), (pub / 'sw.js').read_text()
files = lambda s: json.loads(re.search(r"const FILES=(\[[^\]]*\])", s).group(1).replace("'", '"'))
assert files(app) == files(sw), 'app.jsとsw.jsのFILESが不一致'
assert {f[2:] for f in files(sw) if f != './'} == allowed - {'sw.js'}, 'SWの事前キャッシュがallowlistと不一致'
ver = re.search(r"VERSION='(\d+)'", app).group(1)
assert f"const CACHE='event-nav-v{ver}'" in sw, 'app.jsのVERSIONとsw.jsのCACHEが不一致'
assert "KEY='event-nav-v1'" in app and "indexedDB.open('event-nav-v1',1)" in app, '保存キー/DB名を変更しない（データ互換）'

# CSPとインライン実行の禁止、外部参照なし
html = (pub / 'index.html').read_text()
csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)
for d in ("default-src 'none'", "script-src 'self'", "style-src 'self'", "connect-src 'none'", "object-src 'none'", "base-uri 'none'"):
    assert d in csp, d
assert not re.search(r'<script(?![^>]*\bsrc=)', html) and '<style' not in html and not re.search(r'\son\w+=', html) and 'style=' not in html
for p in pub.iterdir():
    if p.suffix in ('.html', '.css', '.js', '.webmanifest'):
        ext = [u for u in re.findall(r'(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s\'"`)]*', p.read_text()) if 'www.w3.org/2000/svg' not in u]
        assert not ext, (p.name, ext)
for s in (app, sw):
    assert not re.search(r'\b(fetch|XMLHttpRequest|sendBeacon|WebSocket|EventSource)\s*\(', s.replace('||fetch(r)', '')), '想定外の通信API'
    assert 'innerHTML' not in s and 'insertAdjacentHTML' not in s and 'eval(' not in s
man = json.loads((pub / 'manifest.webmanifest').read_text())
for icon in man['icons']:
    b = (pub / icon['src']).read_bytes()
    assert b[:8] == b'\x89PNG\r\n\x1a\n' and '%dx%d' % struct.unpack('>II', b[16:24]) == icon['sizes'], icon
assert 'private-data/' in (root / '.gitignore').read_text().split()

# 手元の個人データ（公開しない）：仕様の分割・優先記号・座標規則
data = {p.stem.upper(): json.loads(p.read_text()) for p in (root / 'private-data').glob('?.json')}
for prof, d in data.items():
    assert d['profile'] == prof and d['schemaVersion'] == 1 and d['eventId'] == 'bungujoshi-2026' and len(d['route']) == 19
    bids = {b['id'] for b in d['booths']}
    ids = [i['id'] for i in d['items']]
    assert len(ids) == len(set(ids)) and all(i['boothId'] in bids for i in d['items'])
    assert len(ids) == {'N': 30, 'Y': 21}[prof], (prof, len(ids))
    for b in d['booths']: assert 0 <= b['xy'][0] <= 1460 and 0 <= b['xy'][1] <= 1056, b
    rows = {}
    for i in d['items']:
        m = re.fullmatch(r'r(\d+)-(\d+)', i['id']); assert m, i['id']
        rows.setdefault(int(m[1]), []).append(int(m[2]))
        assert i['period'] in ('AM', 'PM') and i['priority'] in ('', '★', '♡'), i
        assert (i['priority'] == '★') == ('★' in i['name']), ('★は明記商品のみ', i['id'])
        outside = re.sub(r'（[^）]*）|\([^)]*\)|＜[^＞]*＞|「[^」]*」', '', i['name'])
        assert '、' not in outside and '\n' not in i['name'] and i['name'] == i['name'].strip(), ('括弧外の読点・改行で分割', i['id'])
        assert not re.search(r'[:：]$', i['name']), ('末尾コロン', i['id'])
    for r, n in rows.items(): assert sorted(n) == list(range(1, len(n) + 1)), ('分割順の欠番', r)
    by_row = {}
    for i in d['items']: by_row.setdefault(i['id'].split('-')[0], set()).add((i['boothId'], i['period']))
    assert all(len(v) == 1 for v in by_row.values()), '1行は1ブース・1時間帯'
    # AM順路：入口→AM商品のExcel行順のブース。各区間は前の地点から番号位置までの直角の折れ線
    am = d.get('amRoute')
    assert am, (prof, 'amRouteがない')
    assert [s['boothId'] for s in am] == list(dict.fromkeys(i['boothId'] for i in d['items'] if i['period'] == 'AM')), (prof, 'AM順路がExcel順と不一致')
    bxy = {b['id']: b['xy'] for b in d['booths']}
    prev = None
    for s in am:
        path = s['path']
        assert path[-1] == s['xy'] and (path[0] == prev if prev else abs(path[0][0] - 258) + abs(path[0][1] - 990) <= 30), (prof, s['boothId'], '区間の始点・終点')
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(path, path[1:])), (prof, s['boothId'], '直角でない区間')
        assert all(0 <= x <= 1460 and 0 <= y <= 1056 for x, y in path)
        assert ((s['xy'][0] - bxy[s['boothId']][0]) ** 2 + (s['xy'][1] - bxy[s['boothId']][1]) ** 2) ** .5 <= 45, (prof, s['boothId'], '番号がブースから遠い')
        assert all(((s['xy'][0] - x) ** 2 + (s['xy'][1] - y) ** 2) ** .5 >= 20 for x, y in d['route']), (prof, s['boothId'], 'PMの番号と重なる')
        prev = s['xy']
    # PM順路線：元PNGの順路を写した20区間（入口→①…⑲→レジ）。各区間は前の番号から次の番号までの直角の折れ線
    pm = d.get('pmPaths')
    assert pm and len(pm) == 20, (prof, 'pmPathsは20区間')
    stops = [None] + d['route'] + [None]
    for k, path in enumerate(pm):
        assert 2 <= len(path) and all(0 <= x <= 1460 and 0 <= y <= 1056 for x, y in path), (prof, k)
        assert all(a[0] == b[0] or a[1] == b[1] for a, b in zip(path, path[1:])), (prof, k, 'PM：直角でない区間')
        assert (path[0] == stops[k] if k else abs(path[0][0] - 258) + abs(path[0][1] - 990) <= 30) and (path[-1] == stops[k + 1] if k < 19 else True), (prof, k, 'PM：区間の始点・終点')
        assert k == 0 or path[0] == pm[k - 1][-1], (prof, k, 'PM：区間がつながらない')
if set(data) == {'N', 'Y'}:
    n, y = data['N'], data['Y']
    assert n['booths'] == y['booths'] and n['route'] == y['route'] and n['pmPaths'] == y['pmPaths'], 'N/Yでブース・巡回座標・PM順路線が不一致'
    ni, yi = {i['id']: i for i in n['items']}, {i['id']: i for i in y['items']}
    assert all(ni[k] == yi[k] for k in ni.keys() & yi.keys()), '共通（all）商品の内容が不一致'
    rows = {k.split('-')[0] for k in ni.keys() | yi.keys()}
    assert len(rows) == 36 == len(n['booths']), ('Excel実データ36行・36ブース', len(rows))
    assert {i['boothId'] for i in n['items'] + y['items']} == {b['id'] for b in n['booths']}, '商品のないブースは追加しない'
    assert [i['id'] for i in n['items'] if i['boothId'] == 'F-15'] == ['r25-1', 'r25-2', 'r25-3']
    assert any(i['exhibitor'] == 'KOBARU' for i in n['items']) and not any(i['exhibitor'] == 'KOBARU' for i in y['items'])
print('Static checks passed' + (f" (private data: {', '.join(sorted(data))})" if data else ' (no private data)'))
