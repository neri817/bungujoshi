"""ブラウザ統合テスト（依存追加なし）：Python標準ライブラリ + ローカルのChrome（CDP over pipe）。

実行: python3 tests/browser_test.py   （環境変数CHROMEでChromeのパスを指定可）
合成データのみを使う。private-data/がある場合だけ、実データの件数（N30/Y21）も確認する。
Chrome（Blink）での検証であり、iPhone Safari（WebKit）の実機確認の代わりにはならない。
"""
import base64, json, os, re, shutil, signal, socket, struct, subprocess, sys, tempfile, threading, time, zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHROMES = [os.environ.get('CHROME', ''), '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
           shutil.which('google-chrome') or '', shutil.which('chromium') or '', shutil.which('chromium-browser') or '']


class CDP:
    def __init__(self, chrome, profile):
        a_r, a_w = os.pipe(); b_r, b_w = os.pipe()
        args = [chrome, '--headless=new', '--remote-debugging-pipe', f'--user-data-dir={profile}', '--no-first-run',
                '--no-default-browser-check', '--disable-background-networking', '--disable-component-update',
                '--disable-sync', '--disable-extensions', '--mute-audio', 'about:blank']
        self.proc = subprocess.Popen(['/bin/sh', '-c', f'exec "$0" "$@" 3<&{a_r} 4>&{b_w}', *args],
                                     pass_fds=(a_r, b_w), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(a_r); os.close(b_w)
        self.w, self.r = os.fdopen(a_w, 'wb', buffering=0), os.fdopen(b_r, 'rb', buffering=0)
        self.n, self.lock, self.cv = 0, threading.Lock(), threading.Condition()
        self.results, self.events = {}, []
        self.accept_dialogs, self.dialogs, self.requests, self.exceptions = True, [], [], []
        threading.Thread(target=self._read, daemon=True).start()

    def _write(self, method, params=None, session=None):
        with self.lock:
            self.n += 1; i = self.n
            m = {'id': i, 'method': method, 'params': params or {}}
            if session: m['sessionId'] = session
            self.w.write(json.dumps(m).encode() + b'\0')
        return i

    def _read(self):
        buf = b''
        while True:
            chunk = self.r.read(65536)
            if not chunk: return
            buf += chunk
            while b'\0' in buf:
                raw, buf = buf.split(b'\0', 1)
                m = json.loads(raw)
                if 'id' in m:
                    with self.cv: self.results[m['id']] = m; self.cv.notify_all()
                    continue
                meth, p, s = m.get('method'), m.get('params', {}), m.get('sessionId')
                if meth == 'Page.javascriptDialogOpening':
                    self.dialogs.append(p['message'])
                    self._write('Page.handleJavaScriptDialog', {'accept': self.accept_dialogs}, s)
                elif meth == 'Target.attachedToTarget':
                    self._write('Network.enable', {}, p['sessionId'])
                    self._write('Runtime.runIfWaitingForDebugger', {}, p['sessionId'])
                elif meth == 'Network.requestWillBeSent':
                    self.requests.append(p['request']['url'])
                elif meth == 'Runtime.exceptionThrown':
                    self.exceptions.append(p['exceptionDetails'])
                with self.cv: self.events.append(m); self.cv.notify_all()

    def send(self, method, params=None, session=None, timeout=30):
        i = self._write(method, params, session)
        end = time.time() + timeout
        with self.cv:
            while i not in self.results:
                if not self.cv.wait(max(0.01, end - time.time())) and time.time() > end:
                    raise TimeoutError(method)
            m = self.results.pop(i)
        if 'error' in m: raise RuntimeError(f"{method}: {m['error']}")
        return m['result']

    def close(self):
        try: self.send('Browser.close', timeout=5)
        except Exception: pass
        try: self.proc.wait(5)
        except Exception: self.proc.kill()


class Page:
    def __init__(self, cdp, url):
        self.c = cdp
        tid = cdp.send('Target.createTarget', {'url': 'about:blank'})['targetId']
        self.s = cdp.send('Target.attachToTarget', {'targetId': tid, 'flatten': True})['sessionId']
        for m in ('Page.enable', 'Runtime.enable', 'Network.enable', 'DOM.enable'): self.cmd(m)
        # CSP違反を記録（このスクリプト自体はCSPの対象外）
        self.cmd('Page.addScriptToEvaluateOnNewDocument', {'source': "window.__csp=[];document.addEventListener('securitypolicyviolation',e=>__csp.push(e.violatedDirective+' '+e.blockedURI))"})
        self.cmd('Network.setCacheDisabled', {'cacheDisabled': False})
        self.goto(url)

    def cmd(self, m, p=None, timeout=30): return self.c.send(m, p, self.s, timeout)

    def goto(self, url):
        self.cmd('Page.navigate', {'url': url}); self.wait("document.readyState==='complete'&&!!document.getElementById('status')")

    def reload(self):
        self.cmd('Page.reload', {'ignoreCache': False}); time.sleep(0.3)
        self.wait("document.readyState==='complete'&&!!document.getElementById('status')")

    def js(self, expr, timeout=30):
        r = self.cmd('Runtime.evaluate', {'expression': expr, 'awaitPromise': True, 'returnByValue': True}, timeout)
        if 'exceptionDetails' in r: raise RuntimeError(f"JS error in {expr!r}: {r['exceptionDetails']}")
        return r['result'].get('value')

    def wait(self, expr, timeout=20):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.js(expr): return
            except RuntimeError: pass
            time.sleep(0.1)
        raise AssertionError(f'timeout: {expr}  status={self.text("status")!r} message={self.text("message")!r}')

    def text(self, id_):
        try: return self.js(f"document.getElementById('{id_}')?.textContent")
        except Exception: return None

    def upload(self, sel, path):
        doc = self.cmd('DOM.getDocument', {'depth': 0})['root']['nodeId']
        node = self.cmd('DOM.querySelector', {'nodeId': doc, 'selector': sel})['nodeId']
        before = self.text('message')
        self.js("document.getElementById('message').textContent=''")
        self.cmd('DOM.setFileInputFiles', {'files': [str(path)], 'nodeId': node})
        self.wait("document.getElementById('message').textContent!==''")
        return self.text('message')

    def click(self, sel): self.js(f"document.querySelector({json.dumps(sel)}).click()")

    def touch(self, kind, pts):
        self.cmd('Input.dispatchTouchEvent', {'type': kind, 'touchPoints': [{'x': x, 'y': y, 'id': i} for i, (x, y) in enumerate(pts)]})

    def viewbox(self): return [float(v) for v in self.js("document.getElementById('svg').getAttribute('viewBox')||'0 0 1460 1056'").split()]


def png(path, w, h, corrupt=False, garbage=False):
    raw = b'\x00garbage-not-zlib' * 10 if garbage else zlib.compress((b'\0' + b'\xee' * (w * 3)) * h, 1)
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    data = chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', raw[:100] if corrupt else raw) + (b'' if corrupt else chunk(b'IEND', b''))
    path.write_bytes(b'\x89PNG\r\n\x1a\n' + data)


def fixture(profile, n_items=4):
    booths = [{'id': 'X-01', 'name': 'テスト出展者Ａ', 'xy': [200, 300]}, {'id': 'X-02', 'name': 'Sample<b>B</b>', 'xy': [900, 700]},
              {'id': 'X-03', 'name': '空ブース', 'xy': [1300, 200]}]
    items = [{'id': 'r1-1', 'boothId': 'X-01', 'exhibitor': 'テスト出展者Ａ', 'name': 'ペン★', 'priority': '★', 'period': 'AM'},
             {'id': 'r1-2', 'boothId': 'X-01', 'exhibitor': 'テスト出展者Ａ', 'name': 'ノート', 'priority': '', 'period': 'AM'},
             {'id': 'r2-1', 'boothId': 'X-02', 'exhibitor': 'Sample<b>B</b>', 'name': '<img src=x onerror="window.__xss=1">', 'priority': '♡', 'period': 'PM'},
             {'id': 'r3-1', 'boothId': 'X-02', 'exhibitor': 'Sample<b>B</b>', 'name': 'インク', 'priority': '', 'period': 'PM'}][:n_items]
    route = [[100 + i * 60, 500] for i in range(19)]
    am = [{'boothId': 'X-01', 'xy': [230, 300], 'path': [[258, 990], [230, 990], [230, 300]]},
          {'boothId': 'X-03', 'xy': [1300, 230], 'path': [[230, 300], [230, 230], [1300, 230]]}]
    stops = [[258, 990]] + route + [[1384, 783]]
    pm = [[stops[i], stops[i + 1]] for i in range(20)]       # 入口→①…⑲→レジ
    return {'schemaVersion': 1, 'eventId': 'bungujoshi-2026', 'profile': profile, 'items': items, 'booths': booths, 'route': route, 'amRoute': am, 'pmPaths': pm}


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


def serve(directory, port, log):
    p = subprocess.Popen([sys.executable, '-m', 'http.server', str(port), '--bind', '127.0.0.1', '--directory', str(directory)],
                         stdout=log, stderr=log)
    for _ in range(100):
        try: socket.create_connection(('127.0.0.1', port), 0.2).close(); return p
        except OSError: time.sleep(0.05)
    raise RuntimeError('server did not start')


RESULTS = []
def check(name, cond, detail=''):
    RESULTS.append((name, bool(cond)))
    print(('PASS ' if cond else 'FAIL ') + name + (f'  [{detail}]' if detail and not cond else ''))


def main():
    V = int(re.search(r"VERSION='(\d+)'", (ROOT / 'public' / 'app.js').read_text()).group(1)); V2 = V + 1
    chrome = next((c for c in CHROMES if c and Path(c).exists()), None)
    if not chrome: sys.exit('Chromeが見つかりません（環境変数CHROMEで指定）')
    tmp = Path(tempfile.mkdtemp(prefix='event-nav-test-'))
    site, dl, fx = tmp / 'site', tmp / 'downloads', tmp / 'fixtures'
    shutil.copytree(ROOT / 'public', site); dl.mkdir(); fx.mkdir()
    for name, d in {'n.json': fixture('N'), 'y.json': fixture('Y', 3)}.items(): (fx / name).write_text(json.dumps(d, ensure_ascii=False))
    bad = {'notjson.json': '{bad', 'null.json': 'null', 'array.json': '[]',
           'event.json': json.dumps({**fixture('N'), 'eventId': 'other'}),
           'dup.json': json.dumps({**fixture('N'), 'items': fixture('N')['items'] + fixture('N')['items'][:1]}),
           'route.json': json.dumps({**fixture('N'), 'route': fixture('N')['route'][:18]}),
           'xy.json': json.dumps({**fixture('N'), 'booths': [{'id': 'X-01', 'name': 'a', 'xy': [5000, 1]}]}),
           'profile.json': json.dumps({**fixture('N'), 'profile': 'Z'}),
           'backup-state.json': json.dumps({'data': fixture('N'), 'checked': 'r1-1', 'visited': []}),
           'amxy.json': json.dumps({**fixture('N'), 'amRoute': [{'boothId': 'X-01', 'xy': [230, 300], 'path': [[9999, 1]]}]}),
           'ambooth.json': json.dumps({**fixture('N'), 'amRoute': [{'boothId': 'Z-99', 'xy': [230, 300], 'path': [[230, 300]]}]}),
           'pmlen.json': json.dumps({**fixture('N'), 'pmPaths': fixture('N')['pmPaths'][:19]}),
           'pmxy.json': json.dumps({**fixture('N'), 'pmPaths': [[[1, 1], [1, 9999]]] * 20})}
    legacy = {k: v for k, v in fixture('N').items() if k not in ('amRoute', 'pmPaths')}
    (fx / 'legacy-n.json').write_text(json.dumps(legacy, ensure_ascii=False))
    (fx / 'backup-v2.json').write_text(json.dumps({'data': legacy, 'checked': ['r1-2'], 'visited': [3]}, ensure_ascii=False))
    for k, v in bad.items(): (fx / k).write_text(v)
    (fx / 'big.json').write_text(' ' * 2_000_001 + '{}')
    png(fx / 'map.png', 3484, 2519); png(fx / 'small.png', 100, 100); png(fx / 'corrupt.png', 3484, 2519, corrupt=True); png(fx / 'baddata.png', 3484, 2519, garbage=True)
    (fx / 'fake.png').write_text('not a png')
    port = free_port(); origin = f'http://127.0.0.1:{port}'
    log = open(tmp / 'server.log', 'w')
    server = serve(site, port, log)
    cdp = CDP(chrome, tmp / 'profile')
    try:
        cdp.send('Target.setAutoAttach', {'autoAttach': True, 'waitForDebuggerOnStart': False, 'flatten': True})
        cdp.send('Browser.setDownloadBehavior', {'behavior': 'allow', 'downloadPath': str(dl), 'eventsEnabled': True})
        p = Page(cdp, origin + '/')
        # iPhone相当のビューポート（WebKitの再現ではない）
        p.cmd('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 3, 'mobile': True})
        p.cmd('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 5})

        # 1. SW登録とキャッシュ実測
        p.wait(f"document.getElementById('status').textContent.includes('オフライン準備完了 v{V}')")
        check('SW制御下で事前キャッシュ7ファイルを実測', True)
        check('初回は設定タブを表示', p.js("!document.getElementById('settings').hidden"))
        keys = p.js("caches.keys()")
        check(f'キャッシュはevent-nav-v{V}のみ', keys == [f'event-nav-v{V}'], keys)

        # 2. 入力検証（不正JSONは拒否し、保存しない）
        expect = {'notjson.json': 'JSONとして読み込めません', 'null.json': 'データ形式が不正', 'array.json': 'データ形式が不正',
                  'event.json': 'データ形式が不正', 'dup.json': '商品不正', 'route.json': 'データ形式が不正', 'xy.json': 'ブース不正',
                  'profile.json': 'データ形式が不正', 'backup-state.json': '状態不正', 'big.json': '大きすぎ',
                  'amxy.json': 'AM順路不正', 'ambooth.json': 'AM順路不正', 'pmlen.json': 'PM順路不正', 'pmxy.json': 'PM順路不正'}
        for f, msg in expect.items():
            m = p.upload('#json', fx / f)
            check(f'不正JSON拒否: {f}', msg in m and p.js("localStorage.getItem('event-nav-v1')===null"), m)

        # 3. 取り込みと安全なテキスト描画
        m = p.upload('#json', fx / 'n.json')
        check('JSON取り込み', '取り込み完了：N 4件' in m, m)
        check('取り込み後に買い物タブ', not p.js("document.getElementById('list').hidden"))
        check('AM表示2件', p.js("document.querySelectorAll('#items .entry').length") == 2)
        p.js("{const s=document.getElementById('period');s.value='all';s.onchange()}")
        check('全時間4件', p.js("document.querySelectorAll('#items .entry').length") == 4)
        check('HTMLを実行・解釈しない', p.js("!window.__xss&&!document.querySelector('#items img')&&document.getElementById('items').textContent.includes('<img src=x')"))
        check('優先記号の重複なし・♡付与', p.js("[...document.querySelectorAll('#items .entry span')].map(s=>s.firstChild.textContent).join('|')") == 'ペン★|ノート|<img src=x onerror="window.__xss=1"> ♡|インク')

        # 4. チェックの保存
        p.click('#items input[type=checkbox]')
        st = json.loads(p.js("localStorage.getItem('event-nav-v1')"))
        check('チェックを操作ごとに保存', st['checked'] == ['r1-1'], st['checked'])
        check('進捗表示', '1 / 4 購入済み' in p.text('progress'), p.text('progress'))
        p.click('#pending'); check('未購入のみフィルタ', p.js("document.querySelectorAll('#items .entry').length") == 3); p.click('#pending')
        p.js("document.querySelector('nav [data-tab=route]').click()")
        check('巡回は既定でAM・Excel順の地点', p.js("document.getElementById('routePeriod').value") == 'AM' and p.js("document.querySelectorAll('#stops .entry').length") == 2 and p.text('next') == '次の地点：AM 1 / 2（X-01）', p.text('next'))
        p.click('#stops input[type=checkbox]')
        st = json.loads(p.js("localStorage.getItem('event-nav-v1')"))
        check('AM地点の訪問を保存', st['visitedAm'] == ['X-01'] and st['visited'] == [] and p.text('next') == '次の地点：AM 2 / 2（X-03）', (st, p.text('next')))
        p.js("{const s=document.getElementById('routePeriod');s.value='PM';s.onchange()}")
        check('PMに切替で19地点', p.js("document.querySelectorAll('#stops .entry').length") == 19)
        p.click('#stops input[type=checkbox]')
        check('巡回チェックと次の地点', p.text('next') == '次の地点：2 / 19', p.text('next'))
        p.js("{const s=document.getElementById('period');s.value='AM';s.onchange()}")
        check('買い物の時間帯AMで巡回もAM', p.js("document.getElementById('routePeriod').value") == 'AM')
        p.js("{const s=document.getElementById('period');s.value='all';s.onchange()}")

        # 5. PNG検証
        for f, msg in {'fake.png': 'PNG形式ではありません', 'small.png': '指定の会場PNG', 'corrupt.png': '途中で切れています', 'baddata.png': '画像を読み込めません'}.items():
            m = p.upload('#png', fx / f); check(f'不正PNG拒否: {f}', msg in m, m)
        check('不正PNGはIndexedDBに保存しない', p.js("new Promise(r=>{let q=indexedDB.open('event-nav-v1');q.onsuccess=()=>{let g=q.result.transaction('files').objectStore('files').count();g.onsuccess=()=>r(g.result)}})") == 0)
        m = p.upload('#png', fx / 'map.png'); check('PNG取り込み', '地図保存完了' in m, m)

        # 6. 再読み込みで復元
        p.reload()
        p.wait("document.getElementById('status').textContent.includes('地図済み')")
        st = json.loads(p.js("localStorage.getItem('event-nav-v1')"))
        check('再起動後のチェック・巡回・画像の復元', st['checked'] == ['r1-1'] and st['visited'] == [1] and st['visitedAm'] == ['X-01'] and p.js("document.getElementById('image').getAttribute('href').startsWith('blob:')"))
        check('復元後は買い物タブ', not p.js("document.getElementById('list').hidden"))

        # 7. 地図：検索（全角・ハイフン揺れ）、ピン、パン、ピンチ
        p.js("document.querySelector('nav [data-tab=map]').click()")
        p.js("{const q=document.getElementById('query');q.value='ｘ－０２';q.oninput()}")
        check('全角検索', p.js("[...document.querySelectorAll('#results button')].map(b=>b.textContent).join()") == 'X-02 Sample<b>B</b>')
        p.js("{const q=document.getElementById('query');q.value='x01';q.oninput()}")
        check('ハイフンなし検索', p.js("document.querySelectorAll('#results button').length") == 1)
        p.click('#results button')
        vb = p.viewbox(); check('検索結果へズーム', abs(vb[2] - 365) < 1 and abs(vb[0] + vb[2] / 2 - 200) < 1, vb)
        p.js("{const s=document.getElementById('routePeriod');s.value='PM';s.onchange()}")
        check('PM：地図もPM表示（巡回の時間帯に連動）', p.js("document.getElementById('mapMode').value") == 'PM')
        fills = p.js("Object.fromEntries([...document.querySelectorAll('#pins circle')].filter(c=>['200','900'].includes(c.getAttribute('cx'))).map(c=>[c.getAttribute('cx'),c.getAttribute('fill')]))")
        check('PM：ブースの丸はPM商品のX-02（赤紫）＋選択中のX-01（AM商品なのでティール）', fills == {'200': '#00838f', '900': '#9e2859'}, fills)
        r_ = p.js("[...document.querySelectorAll('#pins circle')].filter(c=>['200','900'].includes(c.getAttribute('cx'))).map(c=>+c.getAttribute('r'))")
        check('選択中の丸は通常の約1.4倍', abs(max(r_) / min(r_) - 1.4) < 0.01, r_)
        check('PM：ブース2+番号19、順路線20区間（入口→①…⑲→レジ）', p.js("document.querySelectorAll('#pins circle').length") == 2 + 19 and p.js("document.querySelectorAll('#pins polyline').length") == 20)
        check('PM：線と番号は赤紫、巡回済み①は緑・次の②は橙', p.js("[...document.querySelectorAll('#pins polyline')].every(l=>l.getAttribute('stroke')==='#8c1351')") is True and p.js("[...document.querySelectorAll('#pins circle')].filter(c=>c.getAttribute('cy')==='500'&&['100','160'].includes(c.getAttribute('cx'))).map(c=>c.getAttribute('fill')).join()") == '#27835b,#d9480f')
        sw_ = p.js("[...document.querySelectorAll('#pins polyline')].map(l=>+l.getAttribute('stroke-width'))")
        check('PM：次の地点（②）への区間を強調', sw_[1] > sw_[0] * 1.5 and sw_[2] == sw_[0], sw_)
        p.js("{const s=document.getElementById('mapMode');s.value='none';s.onchange()}")
        check('無印：順路線・番号・ブースの丸なし（選択中のX-01のみ）。巡回の時間帯はそのまま', p.js("document.querySelectorAll('#pins polyline,#pins text').length") == 0 and p.js("[...document.querySelectorAll('#pins circle')].map(c=>c.getAttribute('cx')+','+c.hasAttribute('data-sel')).join()") == '200,true' and p.js("document.getElementById('routePeriod').value") == 'PM')
        p.js("{const s=document.getElementById('mapMode');s.value='AM';s.onchange()}")
        check('AM：順路線2区間・番号2つ（地図上で切替、巡回もAMに）', p.js("document.getElementById('routePeriod').value") == 'AM' and p.js("document.querySelectorAll('#pins polyline').length") == 2 and p.js("[...document.querySelectorAll('#pins text')].map(t=>t.textContent).join()") == '1,2')
        sw_ = p.js("[...document.querySelectorAll('#pins polyline')].map(l=>+l.getAttribute('stroke-width'))")
        check('次の地点への区間を強調', sw_[1] > sw_[0] * 1.5, sw_)
        check('AM順路線はティール', p.js("[...document.querySelectorAll('#pins polyline')].every(l=>l.getAttribute('stroke')==='#00838f')") is True)
        fills = p.js("Object.fromEntries([...document.querySelectorAll('#pins circle')].filter(c=>c.getAttribute('fill')!=='none'&&['200','900'].includes(c.getAttribute('cx'))).map(c=>[c.getAttribute('cx'),c.getAttribute('fill')]))")
        check('AM：ブースの丸はAM商品のX-01のみ（ティール）、PM商品のX-02は出さない', fills == {'200': '#00838f'}, fills)
        check('訪問済みAM地点は緑・次の地点は橙', p.js("[...document.querySelectorAll('#pins circle')].map(c=>c.getAttribute('fill')).filter(f=>f==='#27835b'||f==='#d9480f').join()") == '#27835b,#d9480f')
        fs = p.js("[...document.querySelectorAll('#pins text')].map(t=>Math.round(t.getBoundingClientRect().height))")
        check('番号の文字は拡大率に依存せず読める大きさ', all(9 <= h <= 22 for h in fs), fs)
        widths = p.js("[...document.querySelectorAll('#pins circle:not([data-sel])')].map(c=>Math.round(c.getBoundingClientRect().width))")
        sel = p.js("[...document.querySelectorAll('#pins [data-sel]')].map(e=>[e.tagName,e.getAttribute('cx'),e.getAttribute('cy')])")
        check('選択中のブース（X-01）の丸だけを大きくし最前面に、青いリングはなし', sel == [['circle', '200', '300']] and p.js("document.querySelector('#pins').lastElementChild.hasAttribute('data-sel')") and p.js("document.querySelectorAll('#pins circle[fill=none]').length") == 0, sel)
        check('ピンは拡大率に依存せず画面上18〜26px', all(16 <= w <= 28 for w in widths), widths)
        p.click('#fit'); widths = p.js("[...document.querySelectorAll('#pins circle:not([data-sel])')].map(c=>Math.round(c.getBoundingClientRect().width))")
        check('全体表示でもピンが見える', all(16 <= w <= 28 for w in widths), widths)
        p.click('#plus'); p.click('#plus')
        r = p.js("(()=>{let r=document.getElementById('svg').getBoundingClientRect();return [r.left,r.top,r.width,r.height]})()")
        mx, my = r[0] + r[2] / 2, r[1] + r[3] / 2
        before = p.viewbox()
        p.touch('touchStart', [(mx, my)]); p.touch('touchMove', [(mx - 30, my - 20)]); p.touch('touchMove', [(mx - 60, my - 40)]); p.touch('touchEnd', [])
        after = p.viewbox()
        check('1本指パン', after[0] > before[0] and after[1] > before[1] and abs(after[2] - before[2]) < 0.01, (before, after))
        base = min(r[2] / 1460, r[3] / 1056)
        z0 = 1460 / after[2]
        fx_, fy_ = mx - 40, my + 30  # ピンチ中点
        sx, sy = after[0] + after[2] / 2 + (fx_ - mx) / (base * z0), after[1] + after[3] / 2 + (fy_ - my) / (base * z0)
        p.touch('touchStart', [(fx_ - 30, fy_), (fx_ + 30, fy_)])
        for d in (40, 50, 60): p.touch('touchMove', [(fx_ - d, fy_), (fx_ + d, fy_)])
        p.touch('touchEnd', [])
        vb = p.viewbox(); z1 = 1460 / vb[2]
        sx2, sy2 = vb[0] + vb[2] / 2 + (fx_ - mx) / (base * z1), vb[1] + vb[3] / 2 + (fy_ - my) / (base * z1)
        check('ピンチで拡大', abs(z1 / z0 - 2) < 0.05, (z0, z1))
        check('ピンチ中点の地図座標を固定', abs(sx - sx2) < 1 and abs(sy - sy2) < 1, ((sx, sy), (sx2, sy2)))
        check('横スクロールなし（390px幅）', p.js("document.documentElement.scrollWidth<=innerWidth"))
        Path(tmp / 'map-390.png').write_bytes(base64.b64decode(p.cmd('Page.captureScreenshot')['data']))

        # 8. オフライン（サーバー停止）での起動
        server.send_signal(signal.SIGTERM); server.wait()
        p.reload()
        p.wait("document.getElementById('status').textContent.includes('オフライン準備完了')")
        check('オフライン再起動で本体・状態・画像を表示', p.js("JSON.parse(localStorage.getItem('event-nav-v1')).checked.length===1&&document.getElementById('image').getAttribute('href').startsWith('blob:')"))
        p.goto(origin + '/?source=homescreen')
        try: p.wait("document.getElementById('status').textContent.includes('オフライン準備完了')", 10); ok = True
        except AssertionError: ok = False
        check('オフラインでクエリ付き起動', ok)
        p.goto(origin + '/index.html')
        check('オフラインでindex.html起動', p.js("!!document.getElementById('items')"))

        # 9. 更新制御：新版は待機し、明示操作でのみ適用。HTTPキャッシュの旧版を混入させない
        server = serve(site, port, log)
        for f, a, b in (('sw.js', f"event-nav-v{V}", f"event-nav-v{V2}"), ('app.js', f"VERSION='{V}'", f"VERSION='{V2}'")):
            s = (site / f).read_text(); assert s.count(a) == 1; (site / f).write_text(s.replace(a, b))
        (site / 'app.js').write_text((site / 'app.js').read_text() + '\n// marker-v3\n')
        p.click('#check')
        p.wait("!document.getElementById('update').hidden", 20)
        check('新版は待機し、更新ボタンを表示', p.js(f"document.getElementById('status').textContent.includes('v{V}')"))
        p.reload()
        check('通常の再読み込みでは旧版のまま', p.js(f"document.getElementById('status').textContent.includes('v{V}')||document.getElementById('status').textContent.includes('オフライン未準備')"))
        p.wait("!document.getElementById('update').hidden")
        n_dialog = len(cdp.dialogs)
        p.click('#update')
        p.wait(f"document.getElementById('status').textContent.includes('オフライン準備完了 v{V2}')")
        check('明示適用で確認ダイアログ', len(cdp.dialogs) > n_dialog and 'イベント当日' in cdp.dialogs[-1])
        check('旧キャッシュ削除', p.js("caches.keys()") == [f'event-nav-v{V2}'])
        check('新キャッシュは最新ファイル', p.js(f"caches.open('event-nav-v{V2}').then(c=>c.match(new URL('app.js',location.href).href)).then(r=>r.text()).then(t=>t.includes('marker-v3'))"))
        check('更新後もデータ保持', json.loads(p.js("localStorage.getItem('event-nav-v1')"))['checked'] == ['r1-1'])

        # 10. バックアップ（ダウンロード経路と共有シート経路）
        p.js("navigator.canShare=undefined")
        p.click('#export')
        end = time.time() + 10
        while time.time() < end and not list(dl.glob('backup-N-*.json')): time.sleep(0.1)
        files = list(dl.glob('backup-N-*.json'))
        b = json.loads(files[0].read_text()) if files else {}
        check('バックアップJSONをダウンロード', b.get('checked') == ['r1-1'] and b.get('visited') == [1] and b.get('visitedAm') == ['X-01'] and b.get('data', {}).get('profile') == 'N')
        p.js("window.__shared=null;navigator.canShare=()=>true;navigator.share=async({files})=>{window.__shared=[files[0].name,await files[0].text()]}")
        p.click('#export'); p.wait("window.__shared!==null")
        name, text = p.js("window.__shared")
        check('共有シート経路でファイル共有', name.startswith('backup-N-') and json.loads(text)['checked'] == ['r1-1'])

        # 11. 置換確認：別プロファイル（拒否→維持、承認→置換）、同一プロファイルの再取り込みはチェック引き継ぎ
        cdp.accept_dialogs = False
        p.upload('#json', fx / 'y.json')
        check('別プロファイル取り込みを拒否すると維持', p.text('profile') == 'N' and p.text('message') == '取り込みを取り消しました' and cdp.dialogs[-1] == '現在のNのリストと状態をYに置き換えますか？', cdp.dialogs[-1])
        cdp.accept_dialogs = True
        p.upload('#json', fx / 'n.json')
        check('同一プロファイルのリスト再取り込みでチェック引き継ぎ', json.loads(p.js("localStorage.getItem('event-nav-v1')"))['checked'] == ['r1-1'])
        m = p.upload('#json', fx / 'y.json')
        check('別プロファイルを承認で置換', p.text('profile') == 'Y' and json.loads(p.js("localStorage.getItem('event-nav-v1')"))['checked'] == [], m)
        if files:
            p.upload('#json', files[0])
            check('バックアップから復元', p.text('profile') == 'N' and json.loads(p.js("localStorage.getItem('event-nav-v1')"))['visited'] == [1] and json.loads(p.js("localStorage.getItem('event-nav-v1')"))['visitedAm'] == ['X-01'])
        m = p.upload('#json', fx / 'backup-v2.json')
        st = json.loads(p.js("localStorage.getItem('event-nav-v1')"))
        check('v2形式のバックアップ（visitedAmなし）を復元', st['checked'] == ['r1-2'] and st['visited'] == [3] and st['visitedAm'] == [], m)
        p.js("document.querySelector('nav [data-tab=route]').click()");p.js("{const s=document.getElementById('routePeriod');s.value='AM';s.onchange()}")
        check('AM順路のない旧JSONでは再取り込みを案内', 'AM順路データがありません' in p.text('next') and p.js("document.querySelectorAll('#stops .entry').length") == 0)
        m = p.upload('#json', fx / 'n.json')
        check('最新JSONを同一プロファイルで再取り込み→チェック引き継ぎ・AM順路表示', json.loads(p.js("localStorage.getItem('event-nav-v1')"))['checked'] == ['r1-2'] and p.js("document.querySelectorAll('#stops .entry').length") == 2, m)
        p.upload('#json', fx / 'legacy-n.json')
        check('AM順路のない旧JSONも取り込める', 'AM順路データがありません' in p.text('next'))
        p.js("{const s=document.getElementById('routePeriod');s.value='PM';s.onchange()}")
        check('PM順路線のない旧JSON：PMは番号①〜⑲のみ表示', p.js("document.querySelectorAll('#pins text').length") == 19 and p.js("document.querySelectorAll('#pins polyline').length") == 0)

        # 12. 容量不足時の警告と表示の巻き戻し
        p.js("document.querySelector('nav [data-tab=list]').click()")
        p.js("window.__set=Storage.prototype.setItem;Storage.prototype.setItem=()=>{throw new DOMException('full','QuotaExceededError')}")
        n_dialog = len(cdp.dialogs)
        p.js("window.__cb=document.querySelector('#items input[type=checkbox]:not(:checked)');window.__cbId=[...document.querySelectorAll('#items input[type=checkbox]')].indexOf(window.__cb);window.__cb.click()")
        check('容量不足で警告', len(cdp.dialogs) > n_dialog and '空き容量' in cdp.dialogs[-1])
        check('保存失敗時はチェック表示を戻す', not p.js("document.querySelectorAll('#items input[type=checkbox]')[window.__cbId].checked"))
        p.js("Storage.prototype.setItem=window.__set")

        # 13. 破損したlocalStorageでも地図は復元し、エラーを表示
        p.js("localStorage.setItem('event-nav-v1','{broken')")
        p.reload()
        p.wait("document.getElementById('status').textContent.includes('地図済み')")
        check('localStorage破損時も地図を復元しエラー表示', 'リスト復元エラー' in p.text('message'))

        # 14. 削除（取消→維持、承認→全削除）
        p.upload('#json', fx / 'n.json')
        cdp.accept_dialogs = False; p.click('#reset'); time.sleep(0.3)
        check('削除を取り消すと維持', p.js("localStorage.getItem('event-nav-v1')!==null"))
        cdp.accept_dialogs = True; p.click('#reset'); p.wait("document.getElementById('message').textContent==='削除完了'")
        check('削除でlocalStorageとIndexedDBを消去', p.js("localStorage.getItem('event-nav-v1')===null&&!document.getElementById('image').getAttribute('href')") and
              p.js("new Promise(r=>{let q=indexedDB.open('event-nav-v1');q.onsuccess=()=>{let g=q.result.transaction('files').objectStore('files').count();g.onsuccess=()=>r(g.result)}})") == 0)

        # 15. 手元の実データ（存在する場合のみ・公開しない）
        for prof, cnt in (('n', 30), ('y', 21)):
            f = ROOT / 'private-data' / f'{prof}.json'
            if f.exists():
                p.upload('#json', f)
                p.js("{const s=document.getElementById('period');s.value='all';s.onchange()}")
                check(f'実データ{prof.upper()}の件数{cnt}', p.js("document.querySelectorAll('#items .entry').length") == cnt)
                p.js("{const q=document.getElementById('query');q.value='';q.oninput()}")
                nb = len(json.loads(f.read_text())['booths'])
                found = p.js("JSON.parse(localStorage.getItem('event-nav-v1')).data.booths.filter(b=>{const q=document.getElementById('query');q.value=b.id;q.oninput();return document.querySelectorAll('#results button').length>=1}).length")
                check(f'実データ{prof.upper()}の全{nb}ブースを検索可能', found == nb, found)

        # 16. 通信・CSP・例外
        ext = [u for u in cdp.requests if not (u.startswith(origin + '/') or u.startswith(('blob:', 'data:', 'about:', 'chrome')))]
        check('外部通信なし', not ext, ext[:5])
        check('CSP違反なし', p.js("window.__csp.length===0"), p.js("window.__csp"))
        check('未処理例外なし', not cdp.exceptions, [e.get('text') for e in cdp.exceptions][:3])
    finally:
        cdp.close()
        if server.poll() is None: server.terminate(); server.wait()
        log.close()
    failed = [n for n, ok in RESULTS if not ok]
    print(f'\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed. artifacts: {tmp}')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
