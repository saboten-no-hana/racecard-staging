"""tools/fetch_races.py のテスト（JRA にはアクセスしない。偽の出馬表ページで動かす）

実行: python3 -m unittest discover -s tools -p 'test_*.py'
GitHub では push のたびに .github/workflows/test.yml が実行する。
data/ は一時ディレクトリに差し替えるので、本物の races.json・cache.json は書き換えない。
"""
import io, json, os, sys, tempfile, unittest, warnings
from contextlib import redirect_stdout
from datetime import datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_races as fr

JST = fr.JST
warnings.simplefilter('ignore', ResourceWarning)   # fetch_races.py の json.dump(open(...)) は CPython ではすぐ閉じられる


class FakeJRA:
    """出馬表トップ → 開催のレース一覧 → 全レースまとめ／個別レース／馬のページ を返す偽物。
    races: [{'date': 'YYYY-MM-DD', 'venue_code': '05', 'r': 1, 'umaban': bool, 'horses': [(馬ID, 馬名, 馬主, 状態)]}]"""

    def __init__(self, races):
        self.races = races
        self.fail = 0          # この回数だけ通信エラーにする
        self.past = []         # トップに載せる終わった週の開催（種別 10 のリンク）の (日付, 場コード)
        self.requests = []

    def meetings(self):
        out = {}
        for r in self.races:
            out.setdefault((r['date'], r['venue_code']), []).append(r)
        return out

    @staticmethod
    def ymd8(d):
        return d.replace('-', '')

    def table(self, race, detail):
        y, m, d = map(int, race['date'].split('-'))
        rows = ''
        for i, (hid, name, owner, status) in enumerate(race['horses'], 1):
            num = str(i) if race['umaban'] else ''
            waku = f'<img alt="枠{i}">' if race['umaban'] else ''
            own = f'<p class="owner">{owner}</p>' if detail and race['umaban'] else ''
            st = f'<td>{status}</td>' if status else ''
            rows += (f'<tr><td class="waku">{waku}</td><td class="num">{num}</td>'
                     f'<td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud00{hid}/AA">{name}</a>{own}</td>'
                     f'<td class="age">牡4</td><td class="weight">57.0<span>kg</span></td>'
                     f'<td class="jockey"><a href="#">騎手 {i}</a></td>{st}</tr>')
        venue = fr.VENUES[race['venue_code']]
        return (f'<table><caption><div class="race_header"><div class="date_line">'
                f'<div class="date">{y}年{m}月{d}日（土曜） 4回{venue}7日</div><div class="time">発走時刻：15時00分</div></div>'
                f'<div class="race_number"><img alt="{race["r"]}レース"></div><div class="race_name">テスト特別</div>'
                f'<div class="cell class">2勝クラス</div><div class="cell course">1,600メートル（芝）</div></div></caption>'
                f'<tbody>{rows}</tbody></table>')

    def get(self, _self, cname, post, path):
        _self.count += 1
        self.requests.append(cname)
        if self.fail > 0:
            self.fail -= 1
            raise RuntimeError('取得できませんでした: ' + cname)
        ms = self.meetings()
        # cname: pw01drl00{場2}{年4}{回2}{日2}{年月日8} / pw01des01{同じ} / pw01dde01{場2}{年4}{回2}{日2}{R2}{年月日8}
        if cname == 'pw01dli00/F3':
            return ''.join(f'<a href="x?CNAME=pw01drl10{vc}20260406{self.ymd8(d)}/16"></a>' for d, vc in self.past) + \
                ''.join(f'<a href="x?CNAME=pw01drl00{vc}20260407{self.ymd8(d)}/AB"></a>' for d, vc in ms)
        for (d, vc), races in ms.items():
            if cname.startswith(f'pw01drl00{vc}20260407{self.ymd8(d)}'):
                return ''.join(f'<a href="x?CNAME=pw01dde01{vc}20260407{r["r"]:02d}{self.ymd8(d)}/CD"></a>' for r in races) + \
                    f'<a href="x?CNAME=pw01des01{vc}20260407{self.ymd8(d)}/EF"></a>'
            if cname.startswith(f'pw01des01{vc}20260407{self.ymd8(d)}'):
                return ''.join(self.table(r, False) for r in races)
            for r in races:
                if cname.startswith(f'pw01dde01{vc}20260407{r["r"]:02d}{self.ymd8(d)}'):
                    return self.table(r, True)
        if cname.startswith('pw01dud00'):
            hid = cname[9:19]
            for r in self.races:
                for h in r['horses']:
                    if h[0] == hid:
                        return f'<dl><dt>馬主名</dt><dd>{h[2]}</dd></dl>'
        return ''


def day(n):
    return (datetime.now(JST).date() + timedelta(days=n)).isoformat()


CARROT = '(有)キャロットファーム'
SILK = '(有)シルクレーシング'


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.patches = [mock.patch.object(fr, 'DATA', d), mock.patch.object(fr, 'OUT', os.path.join(d, 'races.json')),
                        mock.patch.object(fr, 'CACHE', os.path.join(d, 'cache.json')), mock.patch.object(fr, 'WAIT', 0),
                        mock.patch.object(fr, 'SEEN', os.path.join(d, 'seen.json')),
                        mock.patch.object(fr, 'REGIST', os.path.join(d, 'regist.json')),
                        mock.patch.object(fr, 'STATUS', os.path.join(d, 'status.json')),
                        mock.patch.object(fr.time, 'sleep', lambda s: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_main(self, jra, args, cache=None, races=None, summary=False):
        if cache is not None:
            json.dump({'clubOf': cache}, open(fr.CACHE, 'w'))
        if races is not None:
            json.dump(races, open(fr.OUT, 'w'))
        env = {}
        if summary:
            env['GITHUB_STEP_SUMMARY'] = os.path.join(self.tmp.name, 'summary.md')
        with mock.patch.object(fr.Fetcher, '_get', lambda s, c, p, path: jra.get(s, c, p, path)), \
                mock.patch.object(sys, 'argv', ['fetch_races.py'] + args), mock.patch.dict(os.environ, env), \
                redirect_stdout(io.StringIO()) as out:
            code = fr.main()
        self.log = out.getvalue()
        data = json.load(open(fr.OUT)) if os.path.exists(fr.OUT) else {'horses': [], 'days': []}
        cache = json.load(open(fr.CACHE))['clubOf'] if os.path.exists(fr.CACHE) else {}
        return code, data, cache


class TestFetch(Base):
    def test_jockey_mark(self):
        """騎手の減量記号は「▲ 名前」の形で取り込む（出馬表の書き方は 10/26 に本物の先週分で確認）"""
        html = ('<table><tbody>'
                '<tr><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud002023100001/AA">ウマ</a></td>'
                '<td class="jockey"><span class="mark jockey" title="3kg減量">▲</span><a href="#" onclick="return doAction(\'/JRADB/accessK.html\', \'pw04kmk001218/8D\');">遠藤 汰月</a></td></tr>'
                '<tr><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud002023100002/AA">ウマ2</a></td>'
                '<td class="jockey"><a href="#">菅原 明良</a></td></tr>'
                '</tbody></table>')
        from bs4 import BeautifulSoup
        rows = fr.parse_rows(BeautifulSoup(html, 'html.parser').select_one('table'))
        self.assertEqual([h['jockey'] for h in rows], ['▲ 遠藤 汰月', '菅原 明良'])

    def test_jockey_without_link(self):
        """短期免許が出たばかりの外国人騎手は、騎手のページへのリンクがなく文字だけ（10/29 の東京の全レースまとめで確認）"""
        html = ('<table><tbody>'
                '<tr><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud002023100003/AA">ウマ3</a></td>'
                '<td class="jockey">A.プーシャン</td></tr>'
                '<tr><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud002023100004/AA">ウマ4</a></td>'
                '<td class="jockey"><span class="mark jockey" title="3kg減量">▲</span>リンク ナシ</td></tr>'
                '<tr><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud002023100005/AA">ウマ5</a></td><td class="jockey"></td></tr>'
                '</tbody></table>')
        from bs4 import BeautifulSoup
        rows = fr.parse_rows(BeautifulSoup(html, 'html.parser').select_one('table'))
        self.assertEqual([h['jockey'] for h in rows], ['A.プーシャン', '▲ リンク ナシ', ''])

    HEADER = ('<div class="race_header"><div class="date_line"><div class="inner">'
              '<div class="cell date">2026年12月12日（土曜） 5回中山3日</div><div class="cell time">発走時刻：<strong>{t}</strong></div></div></div>'
              '<div class="race_title"><div class="race_number"><img alt="{r}レース" src="x.png"/></div>'
              '<h2><span class="race_name">{name}</span></h2><div class="type"><div class="cell class">未勝利</div>'
              '<div class="cell course">1,200<span class="unit">メートル</span><span class="detail">（ダート・右）</span></div></div></div></div>')
    ROW = ('<tr><td class="waku"></td><td class="num"></td>'
           '<td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud00{hid}/AA">{name}</a></td>'
           '<td class="age">牝2</td><td class="weight">55.0<span>kg</span></td><td class="jockey"><a href="#">騎手 {n}</a></td></tr>')

    def test_layout_1210_all_races(self):
        """12/10〜 の全レースまとめ: 見出しが caption の外（li の中で表と並ぶ）。レースごとに自分の li の見出しを使う"""
        lis = ''.join(f'<li><div class="simple">{self.HEADER.format(t=t, r=r, name=nm)}</div>'
                      f'<table class="basic"><caption class="sr-only">出走馬一覧 {r}レース</caption><tbody>'
                      f'{self.ROW.format(hid=f"20241000{r:02d}", name=f"ウマ{r}", n=r)}</tbody></table></li>'
                      for r, t, nm in ((1, '9時55分', '2歳未勝利'), (2, '10時25分', '黒松賞')))
        races = fr.parse_race_tables(f'<div class="all_race"><ul class="syutsuba_unit_list">{lis}</ul></div>')
        self.assertEqual([(r['r'], r['time'], r['raceName'], r['date'], r['venue'], r['dist'], r['surface']) for r in races],
                         [(1, '09:55', '2歳未勝利', '2026-12-12', '中山', 1200, 'ダ'), (2, '10:25', '黒松賞', '2026-12-12', '中山', 1200, 'ダ')])
        self.assertEqual([[(h['horseId'], h['name'], h['sexAge'], h['weight'], h['jockey']) for h in r['horses']] for r in races],
                         [[('2024100001', 'ウマ1', '牝2', '55.0', '騎手 1')], [('2024100002', 'ウマ2', '牝2', '55.0', '騎手 2')]])

    def test_layout_1210_single_race(self):
        """12/10〜 の個別レースの出馬表: 見出しも馬の表もページに1つずつで、li に入っていない（過去の成績の表などは読まない）"""
        html = (f'<div>{self.HEADER.format(t="16時15分", r=12, name="3歳以上2勝クラス")}</div>'
                f'<div><table class="basic"><caption>出馬表</caption><tbody>{self.ROW.format(hid="2021105253", name="ウマ", n=1)}</tbody></table></div>'
                '<div><table><tbody><tr><td>払戻</td></tr></tbody></table></div>')
        races = fr.parse_race_tables(html)
        self.assertEqual([(r['r'], r['time'], len(r['horses'])) for r in races], [(12, '16:15', 1)])

    def test_club_horses_only_and_fields(self):
        """クラブ名義の馬だけを出力し、性齢・斤量・馬番も入る。個人馬主の名前は保存しない"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 11, 'umaban': True,
                        'horses': [('2021000001', 'クラブウマ', CARROT, ''), ('2021000002', 'コジンウマ', '山田太郎', '')]}])
        code, data, cache = self.run_main(jra, [])
        self.assertEqual(code, 0)
        self.assertEqual([h['name'] for h in data['horses']], ['クラブウマ'])
        h = data['horses'][0]
        self.assertEqual((h['clubId'], h['sexAge'], h['weight'], h['umaban'], h['r'], h['venue']), ('carrot', '牡4', '57.0', '1', 11, '東京'))
        self.assertEqual(cache, {'2021000001': 'carrot', '2021000002': ''})
        self.assertNotIn('山田', open(fr.CACHE).read() + open(fr.OUT).read())

    def test_thursday_horse_pages(self):
        """馬番なし（木曜）は、未記録の馬だけ馬のページを読む"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '08', 'r': 3, 'umaban': False,
                        'horses': [('2022000001', 'アタラシイウマ', SILK, ''), ('2022000002', 'キロクズミ', CARROT, '')]}])
        code, data, cache = self.run_main(jra, [], cache={'2022000002': 'carrot'})
        self.assertEqual([h['name'] for h in data['horses']], ['アタラシイウマ', 'キロクズミ'])
        self.assertEqual(sum(1 for c in jra.requests if c.startswith('pw01dud')), 1)
        self.assertFalse(any(c.startswith('pw01dde') for c in jra.requests))   # 馬番なしの時は個別ページを読まない

    def regist(self, rows):
        with open(fr.REGIST, 'w', encoding='utf-8') as fp:
            json.dump({'updated': '', 'counts': {'2026-10-22': len(rows)}, 'horses': {'2026-10-22': rows}}, fp, ensure_ascii=False)

    def test_thursday_regist(self):
        """木曜: 競走馬登録の一覧に馬名と生年が一致する馬は馬のページを読まない。判定は cache.json に記録せず、馬番が出た日に確定する"""
        horses = [('2024000001', 'シンバクラブ', CARROT, ''), ('2024000002', 'シンバコジン', '山田太郎', ''),
                  ('2024000003', 'トシチガイ', SILK, ''), ('2024000004', 'イチランニナイ', '鈴木花子', '')]
        self.regist([['シンバクラブ', '2024-03-01', 'carrot', '父', '母'], ['シンバコジン', '2024-04-01', '', '父', '母'],
                     ['トシチガイ', '2023-04-01', '', '父', '母']])   # 生年が違う → 別の馬とみなして馬のページを読む
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': horses}])
        code, data, cache = self.run_main(jra, [], summary=True)
        self.assertEqual(code, 0)
        self.assertEqual([h['name'] for h in data['horses']], ['シンバクラブ', 'トシチガイ'])
        self.assertEqual(sorted(c[9:19] for c in jra.requests if c.startswith('pw01dud')), ['2024000003', '2024000004'])
        self.assertEqual(cache, {'2024000003': 'silk', '2024000004': ''})   # 一覧で判定した馬は記録しない
        self.assertIn('登録一覧で判定 2', self.log)
        self.assertIn('競走馬登録の一覧で判定（馬のページを読まなかった）: 2頭（うちクラブ馬 1頭）', open(os.path.join(self.tmp.name, 'summary.md'), encoding='utf-8').read())
        # 馬番が出た日: 記録にない馬がいるので個別レースのページを読み、馬主名で確定する
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': horses}])
        code, data, cache = self.run_main(jra, [])
        self.assertTrue(any(c.startswith('pw01dde') for c in jra.requests))
        self.assertEqual(cache['2024000001'], 'carrot')
        self.assertEqual(cache['2024000002'], '')
        self.assertFalse(any(c.startswith('pw01dud') for c in jra.requests))

    def test_thursday_regist_wrong(self):
        """一覧の判定が誤っていても（クラブ馬を「クラブ以外」）、馬番が出た日に個別ページで直る"""
        horses = [('2024000011', 'マチガイ', CARROT, '')]
        self.regist([['マチガイ', '2024-03-01', '', '父', '母']])
        code, data, cache = self.run_main(FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': horses}]), [])
        self.assertEqual(data['horses'], [])
        code, data, cache = self.run_main(FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': horses}]), [])
        self.assertEqual([h['name'] for h in data['horses']], ['マチガイ'])
        self.assertEqual(cache['2024000011'], 'carrot')

    def test_regist_broken(self):
        """regist.json が壊れていても止めず、今までどおり馬のページを読む"""
        with open(fr.REGIST, 'w', encoding='utf-8') as fp:
            fp.write('{壊れている')
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2024000021', 'ウマ', CARROT, '')]}])
        code, data, cache = self.run_main(jra, [])
        self.assertEqual(code, 0)
        self.assertEqual([h['name'] for h in data['horses']], ['ウマ'])
        self.assertEqual(cache, {'2024000021': 'carrot'})
        self.assertIn('regist.json を読めなかった', self.log)

    def test_recheck_club_horse_that_left_club(self):
        """クラブ馬と記録済みでも、馬番が出た明日以降のレースでは個別ページで確かめ直す（地方から戻った馬）"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True,
                        'horses': [('2020000001', 'モドッテキタ', '地方太郎', ''), ('2020000002', 'クラブノママ', CARROT, '')]}])
        code, data, cache = self.run_main(jra, [], cache={'2020000001': 'carrot', '2020000002': 'carrot'})
        self.assertEqual([h['name'] for h in data['horses']], ['クラブノママ'])
        self.assertEqual(cache['2020000001'], '')
        self.assertIn('名義が変わった: モドッテキタ', self.log)

    def test_no_recheck_for_today(self):
        """今日のレースは確かめ直さない（前日の取得で確認済み）"""
        jra = FakeJRA([{'date': day(0), 'venue_code': '05', 'r': 1, 'umaban': True,
                        'horses': [('2020000002', 'クラブノママ', CARROT, '')]}])
        self.run_main(jra, [], cache={'2020000002': 'carrot'})
        self.assertFalse(any(c.startswith('pw01dde') for c in jra.requests))

    def test_scratched_status(self):
        jra = FakeJRA([{'date': day(1), 'venue_code': '09', 'r': 5, 'umaban': True,
                        'horses': [('2021000003', 'トリケシ', CARROT, '取消')]}])
        _, data, _ = self.run_main(jra, [])
        self.assertEqual(data['horses'][0]['status'], '取消')


class TestModes(Base):
    def test_umaban_waits_then_ready(self):
        """馬番待ち → 馬番が出たら取得して終わる。五月雨の取り直しでは確かめ直しの個別ページを読み直さない"""
        race = {'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2020000002', 'クラブノママ', CARROT, '')]}
        jra = FakeJRA([race])
        calls = {'n': 0}
        orig = jra.get

        def get(s, c, p, path):
            if c == 'pw01dli00/F3':
                calls['n'] += 1
                if calls['n'] == 2:
                    race['umaban'] = True
            return orig(s, c, p, path)
        jra.get = get
        code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      cache={'2020000002': 'carrot'})
        self.assertEqual(code, 0)
        self.assertEqual(data['horses'][0]['umaban'], '1')
        self.assertEqual(sum(1 for c in jra.requests if c.startswith('pw01dde')), 1)

    def test_transient_error_recovers(self):
        """見張り中の通信エラーは、その回だけ。次の回で取れれば exit 0"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}])
        jra.fail = 2
        code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'])
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 1)

    def test_single_run_error_fails(self):
        """1回だけの取得（安全網・手動）が通信エラーなら exit 1"""
        jra = FakeJRA([])
        jra.fail = 99
        code, _, _ = self.run_main(jra, [])
        self.assertEqual(code, 1)

    def test_records_kept_when_attempt_fails(self):
        """試行の途中で止まっても（通信エラー）、それまでに分かった名義は cache.json に残す（次の試行で読み直さないため）"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '08', 'r': 3, 'umaban': False,
                        'horses': [('2022000001', 'サキニヨム', SILK, ''), ('2022000002', 'ツギデオチル', CARROT, '')]}])
        orig = jra.get

        def get(s, c, p, path):
            if c.startswith('pw01dud002022000002'):
                raise RuntimeError('取得できませんでした: ' + c)
            return orig(s, c, p, path)
        jra.get = get
        code, data, cache = self.run_main(jra, [])
        self.assertEqual(code, 1)
        self.assertEqual(cache, {'2022000001': 'silk'})   # 1頭目の名義は残っている
        self.assertEqual(data['horses'], [])              # races.json は書かない（途中のものを公開しない）

    def test_persistent_error_fails(self):
        """最後まで通信エラーで一度も取れなければ exit 1"""
        jra = FakeJRA([])
        jra.fail = 10 ** 6
        soon = (datetime.now(JST) + timedelta(minutes=1)).strftime('%H:%M')
        code, _, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', soon, '--watch-until', soon, '--interval', '5'])
        self.assertEqual(code, 1)

    def test_confirm_new_day(self):
        """confirm: races.json にない新しい開催日が載ったら取得する"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': r, 'umaban': False,
                        'horses': [(f'20210001{r:02d}', f'ウマ{r}', CARROT, '')]} for r in range(1, 13)])
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 12)

    def test_confirm_status(self):
        """confirm: 新しい開催日の出走確定を見つけたら、読むページの数から見込み時刻を出して「集計中」を書き（push を頼む）、
        取得が終わったら done にする。テストでは RACECARD_PUSH_STATUS がないので push はしない"""
        horses = lambda r: [(f'20210002{r:02d}', f'シンキ{r}', CARROT if r % 2 else '山田太郎', ''), (f'20210003{r:02d}', f'キロク{r}', CARROT, '')]
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': r, 'umaban': False, 'horses': horses(r)} for r in range(1, 13)])
        calls = []
        real = fr.write_status
        with mock.patch.object(fr, 'write_status', lambda st, push=False: (calls.append((dict(st), push)), real(st, push))[1]):
            code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                          cache={f'20210003{r:02d}': 'carrot' for r in range(1, 13)},
                                          races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 18)
        first, push = calls[0]
        self.assertTrue(push)
        self.assertEqual((first['state'], first['dates'], first['pages']), ('collecting', [day(2)], 12))   # 記録にない12頭の馬のページ
        self.assertGreater(first['eta'], first['since'])
        self.assertEqual(calls[-1][0]['state'], 'done')
        self.assertEqual(json.load(open(fr.STATUS, encoding='utf-8'))['state'], 'done')
        self.assertEqual(sum(1 for c in jra.requests if c.startswith('pw01des')), 1)   # 見積もりで開催のページを読み直していない

    def test_status_not_for_once(self):
        """1回だけの取得（安全網・手動実行）では「集計中」を出さない"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000401', 'ウマ', CARROT, '')]}])
        self.run_main(jra, [])
        self.assertFalse(os.path.exists(fr.STATUS))

    def test_umaban_status(self):
        """umaban: 翌日の馬番が出たのを見つけたら「取得中」（kind umaban・翌日の日付）を書いて push を頼み、終わったら done にする（12/11〜）"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': r, 'umaban': True,
                        'horses': [(f'20210005{r:02d}', f'バンゴウ{r}', CARROT, ''), (f'20210006{r:02d}', f'タニン{r}', '山田太郎', '')]} for r in range(1, 4)])
        calls = []
        real = fr.write_status
        with mock.patch.object(fr, 'write_status', lambda st, push=False: (calls.append((dict(st), push)), real(st, push))[1]):
            code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                          cache={f'20210005{r:02d}': 'carrot' for r in range(1, 4)})
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 3)
        first, push = calls[0]
        self.assertTrue(push)
        self.assertEqual((first['state'], first['kind'], first['dates'], first['pages']), ('collecting', 'umaban', [day(1)], 3))   # 個別レース3ページ
        self.assertEqual((calls[-1][0]['state'], calls[-1][0]['kind']), ('done', 'umaban'))

    def test_umaban_waiting_no_status(self):
        """umaban: 馬番がまだ出ていない間は「取得中」を出さない"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2021000701', 'マダ', CARROT, '')]}])
        self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '00:01', '--interval', '0'], cache={'2021000701': 'carrot'})
        self.assertFalse(os.path.exists(fr.STATUS))

    def at_today(self, hhmm):
        h, m = map(int, hhmm.split(':'))
        return datetime.now(JST).replace(hour=h, minute=m, second=0, microsecond=0).isoformat(timespec='minutes')

    def test_umaban_second_run_skips(self):
        """馬番の見張りが2回目に動いた時（外からの起動と定期実行が重なった時など）は JRA にアクセスしない（10/26〜）"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}])
        done = {'updated': self.at_today('10:21'), 'days': [{'date': day(1), 'venues': ['東京']}],
                'horses': [{'date': day(1), 'horseId': '2021000001', 'umaban': '1', 'status': ''},
                           {'date': day(1), 'horseId': '2021000002', 'umaban': '', 'status': '取消'}]}
        code, _, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=done, summary=True)
        self.assertEqual((code, jra.requests), (0, []))
        self.assertIn('取得済み', open(os.path.join(self.tmp.name, 'summary.md'), encoding='utf-8').read())

    def test_umaban_runs_when_not_done_today(self):
        """馬番がそろっていても、今日の取得でなければ（木曜からのGIだけ等）いつも通り読む。馬番が欠けていても読む"""
        race = {'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}
        for upd, uma in ((datetime.now(JST) - timedelta(days=1)).isoformat(timespec='minutes'), '1'), (self.at_today('10:21'), ''):
            jra = FakeJRA([race])
            races = {'updated': upd, 'days': [{'date': day(1), 'venues': ['東京']}], 'horses': [{'date': day(1), 'horseId': '2021000001', 'umaban': uma, 'status': ''}]}
            code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=races)
            self.assertEqual(code, 0)
            self.assertTrue(jra.requests)
            self.assertEqual(data['horses'][0]['umaban'], '1')

    def last_day_races(self, upd):
        """開催の最終日（今日）と前日のクラブ馬が入った races.json"""
        def h(hid, name, d, venue, r, jockey, status=''):
            return {'key': f'{d}|{venue}|{r}|{hid}', 'horseId': hid, 'name': name, 'clubId': 'carrot', 'date': d, 'venue': venue, 'r': r,
                    'time': '15:00', 'raceName': 'テスト特別', 'grade': '', 'cls': '2勝クラス', 'surface': '芝', 'dist': 1600,
                    'jockey': jockey, 'waku': '1', 'umaban': '1', 'sexAge': '牡4', 'weight': '57.0', 'status': status}
        return {'source': 'JRAホームページ 出馬表', 'updated': upd,
                'days': [{'date': day(-1), 'venues': ['東京']}, {'date': day(0), 'venues': ['東京', '京都']}],
                'horses': [h('2021000001', 'キノウノウマ', day(-1), '東京', 1, '騎手 1'),
                           h('2021000011', 'キョウノウマ', day(0), '東京', 11, '騎手 1'),
                           h('2021000012', 'キョウノウマニ', day(0), '東京', 11, '騎手 X')]}

    def test_last_day_refresh(self):
        """開催の最終日（翌日に開催がなく新しい開催日もない日）は、当日の出馬表を読み直して取消・除外・騎手を反映する（11/18〜）。
        ほかの日の馬は残し、名義の確かめ直し・馬のページは読まない。クラブ馬のいない場（京都）は読まない"""
        jra = FakeJRA([{'date': day(0), 'venue_code': '05', 'r': 11, 'umaban': True,
                        'horses': [('2021000011', 'キョウノウマ', CARROT, '取消'), ('2021000012', 'キョウノウマニ', CARROT, ''), ('2019000099', 'タニンノウマ', '山田 太郎', '')]},
                       {'date': day(0), 'venue_code': '08', 'r': 1, 'umaban': True, 'horses': [('2019000098', 'キョウトノウマ', '山田 太郎', '')]}])
        old = (datetime.now(JST) - timedelta(days=1)).isoformat(timespec='minutes')
        code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races=self.last_day_races(old), summary=True)
        self.assertEqual(code, 0)
        by = {x['horseId']: x for x in data['horses']}
        self.assertEqual(len(by), 3)                                   # 前日の馬も残る
        self.assertEqual(by['2021000011']['status'], '取消')
        self.assertEqual(by['2021000012']['jockey'], '騎手 2')         # 騎手の変更
        self.assertEqual(by['2021000001']['jockey'], '騎手 1')
        self.assertNotEqual(data['updated'], old)
        self.assertEqual(len(jra.requests), 3)                         # トップ＋東京のレース一覧・全レースまとめ
        self.assertFalse([c for c in jra.requests if c.startswith(('pw01dde', 'pw01dud'))])
        self.assertIn('当日の出馬表だけ読み直した', open(os.path.join(self.tmp.name, 'summary.md'), encoding='utf-8').read())

    def test_last_day_refresh_no_change(self):
        """当日の出馬表に変化がなければ races.json は書き換えない"""
        jra = FakeJRA([{'date': day(0), 'venue_code': '05', 'r': 11, 'umaban': True,
                        'horses': [('2021000011', 'キョウノウマ', CARROT, ''), ('2021000012', 'キョウノウマニ', CARROT, '')]}])
        races = self.last_day_races('2026-01-01T10:00+09:00')
        races['horses'][2]['jockey'] = '騎手 2'
        code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=races)
        self.assertEqual((code, data['updated'], len(jra.requests)), (0, '2026-01-01T10:00+09:00', 3))

    def test_no_meeting_today_reads_top_only(self):
        """今日も翌日も開催がなく新しい開催日もない平日は、今までどおりトップだけ読んで終わる"""
        jra = FakeJRA([{'date': day(-1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000001', 'キノウノウマ', CARROT, '')]}])
        races = self.last_day_races('2026-01-01T10:00+09:00')
        races['horses'] = races['horses'][:1]
        races['days'] = races['days'][:1]
        code, data, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=races)
        self.assertEqual((code, len(jra.requests), data['updated']), (0, 1, '2026-01-01T10:00+09:00'))

    def test_confirm_second_run_skips(self):
        """出走確定の見張りが2回目に動いた時（今日15時以降に先の開催日を取得済み）は JRA にアクセスしない（10/26〜）"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}])
        done = {'updated': self.at_today('16:02'), 'days': [{'date': day(2), 'venues': ['東京']}, {'date': day(3), 'venues': ['東京']}], 'horses': []}
        code, _, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=done)
        self.assertEqual((code, jra.requests), (0, []))

    def test_confirm_runs_after_morning_update(self):
        """朝の馬番の取得で更新されただけなら（金曜など）、出走確定の見張りはいつも通り動く"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': r, 'umaban': False, 'horses': [(f'20210001{r:02d}', f'ウマ{r}', CARROT, '')]} for r in range(1, 13)])
        races = {'updated': self.at_today('10:15'), 'days': [{'date': day(1), 'venues': ['東京']}], 'horses': []}
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'], races=races)
        self.assertEqual(code, 0)
        self.assertTrue(jra.requests)
        self.assertEqual(len(data['horses']), 12)

    def frozen_now(self, hhmm, date=None):
        """main() の中の「今」を、今日（date があればその日）の hh:mm に固定する（起動の遅れを再現するため）"""
        h, m = map(int, hhmm.split(':'))
        t = datetime.now(JST).replace(hour=h, minute=m, second=0, microsecond=0)
        if date:
            t = datetime.fromisoformat(date).replace(hour=h, minute=m, tzinfo=JST)
        class Frozen(datetime):
            @classmethod
            def now(cls, tz=None):
                return t.astimezone(tz) if tz else t.replace(tzinfo=None)
        return mock.patch.object(fr, 'datetime', Frozen)

    def test_late_schedule_skips(self):
        """定期実行が遅れて日付をまたいだ時（11/24 は 13:45 の回が 0:20 に起動）は、翌日の開始まで待たずに JRA にアクセスせず終わる（11/24〜）"""
        for args in (['--mode', 'confirm', '--start', '15:45', '--until', '18:30', '--watch-until', '16:35'],
                     ['--mode', 'umaban', '--start', '10:05', '--until', '12:00']):
            with self.subTest(mode=args[1]):
                jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}])
                def no_sleep(s):   # 待とうとしたらその場で失敗にする（以前の動きだと止まらなくなるため）
                    raise AssertionError(f'{s / 60:.0f}分待とうとした')
                with self.frozen_now('00:20'), mock.patch.object(fr.time, 'sleep', no_sleep):
                    code, _, _ = self.run_main(jra, args + ['--interval', '0'], summary=True)
                self.assertEqual((code, jra.requests), (0, []))
                self.assertIn('見張らない', self.log)
                self.assertIn('JRA にはアクセスしていない', open(os.path.join(self.tmp.name, 'summary.md'), encoding='utf-8').read())

    def test_usual_wait_still_runs(self):
        """いつもの起動（13:45 → 15:45 の120分待ち、08:45 → 10:05 の80分待ち）は、これまで通り待ってから読む"""
        for hhmm, args, minutes in (('13:45', ['--mode', 'confirm', '--start', '15:45', '--until', '18:30'], 120),
                                    ('08:45', ['--mode', 'umaban', '--start', '10:05', '--until', '12:00'], 80)):
            with self.subTest(mode=args[1]):
                jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': r, 'umaban': True, 'horses': [(f'20210001{r:02d}', f'ウマ{r}', CARROT, '')]} for r in range(1, 13)])
                slept = []
                with self.frozen_now(hhmm), mock.patch.object(fr.time, 'sleep', slept.append):
                    code, data, _ = self.run_main(jra, args + ['--interval', '0'], races={'days': [], 'horses': []})
                self.assertEqual(code, 0)
                self.assertEqual(slept[0], minutes * 60)
                self.assertTrue(jra.requests)
                self.assertEqual(len(data['horses']), 12)

    def test_format_error(self):
        """出馬表トップにリンクはあるのに形式が読めない → exit 1"""
        jra = FakeJRA([])

        def broken_top(s, c, p, path):
            s.count += 1
            return '<a href="x?CNAME=pw01drlXXXX/AB"></a>'
        jra.get = broken_top
        code, _, _ = self.run_main(jra, [])
        self.assertEqual(code, 1)

    # ---- ページの形の確認（12/10〜）
    def mangle(self, jra, fn, prefix='pw01des'):
        """偽の JRA の返すページのうち、prefix で始まるものを fn で書き換える"""
        orig = jra.get

        def get(s, c, p, path):
            html = orig(s, c, p, path)
            return fn(html) if c.startswith(prefix) else html
        jra.get = get

    def twelve(self, umaban=False, owner=CARROT):
        return FakeJRA([{'date': day(2), 'venue_code': '05', 'r': r, 'umaban': umaban,
                         'horses': [(f'20210001{r:02d}', f'ウマ{r}', owner, '')]} for r in range(1, 13)])

    def test_page_format_stops_at_once(self):
        """12/10 の再現: 全レースまとめは取れたのに見出しを読めず0レース → 「まだ出ていない」とみなさず、その場で失敗にする。
        見張りは続けない（以前は 18:30 まで5分おきに空振りした）"""
        import re
        jra = self.twelve()
        self.mangle(jra, lambda h: re.sub(r'<caption>.*?</caption>', '', h))
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []}, summary=True)
        self.assertEqual(code, 1)
        self.assertEqual(len(jra.requests), 3)   # トップ・開催のページ・全レースまとめの1回だけ
        self.assertIn('12頭いるのに、0頭しか読めなかった', self.log)
        self.assertIn('ページの形が変わった可能性', open(os.path.join(self.tmp.name, 'summary.md')).read())
        self.assertEqual(data['horses'], [])

    def test_page_format_partly(self):
        """12レースのうち1つだけ読めない（読めた頭数が8割以上）→ 取れた分は保存して、最後に失敗にする"""
        import re
        jra = self.twelve()
        self.mangle(jra, lambda h: re.sub(r'<caption>.*?</caption>', '', h, count=1))
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 1)
        self.assertEqual(len(data['horses']), 11)
        self.assertIn('12頭いるのに、11頭しか読めなかった', self.log)

    def test_page_partly_only_once(self):
        """載る途中で1回だけ一部が読めなかった → 次の試行で揃えば失敗にしない（気づきは最後の試行の分だけで判断する）"""
        import re
        jra = self.twelve()
        n = {'des': 0}

        def fn(h):
            n['des'] += 1
            return re.sub(r'<caption>.*?</caption>', '', h, count=1) if n['des'] == 1 else h
        self.mangle(jra, fn)
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 12)

    def test_page_fields_missing(self):
        """どの馬も騎手が読めない（列の作りの変更）→ 取れた分は保存して、最後に失敗にする"""
        import re
        jra = self.twelve()
        self.mangle(jra, lambda h: re.sub(r'<td class="jockey">.*?</td>', '<td class="jockey"></td>', h))
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 1)
        self.assertEqual(len(data['horses']), 12)
        self.assertIn('どの馬も騎手が読めない', self.log)

    def test_page_ok_no_warning(self):
        """ふつうのページでは気づきを出さない（表の外の馬のリンク＝コースレコード・除外対象馬は数えない）"""
        html = ('<div class="record_unit"><a href="/JRADB/accessU.html?CNAME=pw01dud001999100001/AA">レコード馬</a></div>'
                + ''.join(f'<div class="exclusion_unit"><a href="/JRADB/accessU.html?CNAME=pw01dud00202010000{i}/AA">除外{i}</a></div>' for i in range(5))
                + self.twelve().table(self.twelve().races[0], False))
        fr.shape_notes.clear()
        self.assertEqual(len(fr.parse_checked(html, 'テスト')), 1)
        self.assertEqual(fr.shape_notes, [])
        # 表を使わない作りになった（馬のリンクはあるのに表の行がない）→ その場で失敗
        with self.assertRaises(fr.PageFormatError):
            fr.parse_checked(html.replace('<table>', '<div>').replace('</table>', '</div>').replace('<tr>', '<p>').replace('</tr>', '</p>'), 'テスト')

    BACKNUMBER = ('<div class="backnumber_block mt40"><table class="basic narrow-xy"><caption>過去5年の成績</caption><tbody>'
                  + ''.join(f'<tr><td class="year">202{i}</td><td class="horse"><a href="/JRADB/accessU.html?CNAME=pw01dud00201{i}000001/AA">カコノカチウマ{i}</a></td>'
                            f'<td class="jockey"><a href="#">騎手</a></td></tr>' for i in range(5))
                  + '</tbody></table></div>')

    def new_layout(self, html):
        """12/10〜 の作り: 見出し（.race_header）を表の caption の外に出す"""
        import re
        m = re.search(r'<caption>(.*?)</caption>', html)
        return m.group(1) + html.replace(m.group(0), '<caption class="sr-only">出馬表</caption>')

    def test_detail_with_backnumber(self):
        """重賞の個別レースの出馬表（馬番つき）には「過去5年の成績」の表もある → その表は数えず、出走馬の表だけ読む
        （12/11 の阪神JFで確認。以前は表が2つあるので見出しを決められず0頭と読み、形の確認で取得ごと止めていた）"""
        jra = self.twelve(umaban=True)
        html = self.new_layout(jra.table(jra.races[0], True)) + self.BACKNUMBER
        fr.shape_notes.clear()
        races = fr.parse_checked(html, 'テスト')
        self.assertEqual(len(races), 1)
        self.assertEqual(races[0]['r'], 1)
        self.assertEqual(len(races[0]['horses']), len(jra.races[0]['horses']))
        self.assertTrue(all(h['owner'] and h['umaban'] and h['waku'] for h in races[0]['horses']))
        self.assertEqual(fr.shape_notes, [])
        self.assertEqual(fr.horse_rows(html)[0], len(jra.races[0]['horses']))   # 過去5年の成績の行は数えない

    def test_umaban_day_with_graded_race(self):
        """馬番の出た日: 個別レースのページ（新しい作り・過去5年の成績つき）で馬主名を確かめて、全レースを保存する"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': r, 'umaban': True,
                        'horses': [(f'20210000{r:02d}', f'クラブウマ{"アイウエオカキクケコサシス"[r - 1]}', CARROT, ''),
                                   (f'20220000{r:02d}', f'コジンウマ{"アイウエオカキクケコサシス"[r - 1]}', '個人', '')]} for r in range(1, 13)])
        self.mangle(jra, lambda h: self.new_layout(h) + self.BACKNUMBER, prefix='pw01dde')
        code, data, _ = self.run_main(jra, [])
        self.assertEqual(code, 0, self.log)
        self.assertEqual(len(data['horses']), 12)
        self.assertTrue(all(h['umaban'] and h['waku'] for h in data['horses']))
        self.assertNotIn('ページの作りが変わった', self.log)

    def test_umaban_never_appears(self):
        """馬番の見張りで、締め切りまで翌日の馬番を1頭も読めない → 失敗にする（12/10〜。以前は 0）"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': False, 'horses': [('2020000002', 'クラブノママ', CARROT, '')]}])
        code, _, _ = self.run_main(jra, ['--mode', 'umaban', '--start', '00:00', '--until', '00:01', '--interval', '0'],
                                   cache={'2020000002': 'carrot'})
        self.assertEqual(code, 1)
        self.assertIn('翌日の馬番を1頭も読めなかった', self.log)

    def run_without_owner(self, date, hhmm, races=None):
        """日曜（12/27）のGIだけ馬番が出ていて、個別レースのページに馬主名が1頭も載っていない時の取得を、date の hh:mm に動かす"""
        import re
        jra = FakeJRA([{'date': '2026-12-27', 'venue_code': '06', 'r': 11, 'umaban': True,
                        'horses': [('2021000001', 'クラブウマ', CARROT, ''), ('2021000002', 'コジンウマ', '個人', '')]}])
        self.mangle(jra, lambda h: re.sub(r'<p class="owner">.*?</p>', '', h), prefix='pw01dde')
        path = os.path.join(self.tmp.name, 'summary.md')
        if os.path.exists(path):   # 要約は追記なので、前の回の分を消す
            os.remove(path)
        with self.frozen_now(hhmm, date):
            code, data, _ = self.run_main(jra, [], cache={}, races=races or {'days': [], 'horses': []}, summary=True)
        # どちらの場合も、馬のページで確かめて取得は続ける
        self.assertEqual([h['name'] for h in data['horses']], ['クラブウマ'])
        self.assertEqual(sum(1 for c in jra.requests if c.startswith('pw01dud')), 2)
        return code, open(path, encoding='utf-8').read()

    def test_detail_without_owner(self):
        """金曜10時以降: 馬番つきの個別レースで馬主名が1頭も読めない → 取得は続け、最後に失敗にする"""
        for date, hhmm in (('2026-12-25', '10:05'), ('2026-12-26', '10:05'), ('2026-12-23', '15:45')):
            with self.subTest(date=date, hhmm=hhmm):
                code, summary = self.run_without_owner(date, hhmm)
                self.assertEqual(code, 1)
                self.assertIn('どの馬も馬主名が読めない', self.log)
                self.assertIn('最後に失敗にした', summary)

    def test_detail_without_owner_friday_after_thursday_numbers(self):
        """金曜 10:05 の回: 木曜に馬番が出ていたGIは、馬主名がまだ載っていなくても失敗にしない（12/25 の 10:05 がこの形）。
        金曜12時以降・土曜、また今日の取得で初めて馬番が入ったレースは、これまで通り失敗にする"""
        def before(updated, umaban='3'):
            return {'updated': updated, 'days': [{'date': '2026-12-27', 'venues': ['中山']}],
                    'horses': [{'date': '2026-12-27', 'venue': '中山', 'r': 11, 'umaban': umaban, 'name': 'クラブウマ'}]}
        thu, fri = '2026-12-24T19:06+09:00', '2026-12-25T10:06+09:00'
        for date, hhmm, races, want in (('2026-12-25', '10:05', before(thu), 0), ('2026-12-25', '11:59', before(thu), 0),
                                        ('2026-12-25', '12:00', before(thu), 1), ('2026-12-26', '10:05', before(thu), 1),
                                        ('2026-12-25', '10:05', before(thu, ''), 1), ('2026-12-25', '10:20', before(fri), 1)):
            with self.subTest(date=date, hhmm=hhmm, updated=races['updated'], umaban=races['horses'][0]['umaban']):
                code, _ = self.run_without_owner(date, hhmm, races)
                self.assertEqual(code, want, self.log)

    def test_detail_without_owner_on_thursday(self):
        """木曜のうちに馬番が出るGIは、まだ馬主名が載っていない → 失敗にも警告にもしない（12/25〜。12/24 の3回の失敗）。
        木曜 19:05 の定期実行が遅れて金曜 02:06 に動いた時も同じ"""
        for date, hhmm in (('2026-12-24', '15:45'), ('2026-12-24', '19:05'), ('2026-12-25', '02:06'), ('2026-12-25', '09:59')):
            with self.subTest(date=date, hhmm=hhmm):
                code, summary = self.run_without_owner(date, hhmm)
                self.assertEqual(code, 0, self.log)
                self.assertNotIn('::warning::', self.log)
                self.assertNotIn('::error::', self.log)
                self.assertIn('2026-12-27 中山11R: 馬番は出たが馬主名はまだ載っていない', self.log)
                self.assertIn('馬主名がまだ載っていないレース', summary)

    def test_past_week_links_only(self):
        """トップに終わった週の開催（pw01drl10…）だけが載っている平日 → 形式エラーにせず、出馬表は読まない（10/21 の失敗）"""
        jra = FakeJRA([])
        jra.past = [(day(-4), '05'), (day(-4), '08')]
        code, _, _ = self.run_main(jra, [])
        self.assertEqual(code, 0)
        self.assertEqual(jra.requests, ['pw01dli00/F3'])
        with mock.patch.object(fr.Fetcher, '_get', lambda s, c, p, path: jra.get(s, c, p, path)), redirect_stdout(io.StringIO()):
            self.assertEqual(fr.attempt(fr.Fetcher(), [], 'confirm', {'known': set()}), 'waiting')   # 木曜の見張りは続ける

    def test_past_week_links_with_new_day(self):
        """終わった週の開催と新しい開催日が並んで載っている → 新しい開催日だけ読んで取得する"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': r, 'umaban': False,
                        'horses': [(f'20210001{r:02d}', f'ウマ{r}', CARROT, '')]} for r in range(1, 13)])
        jra.past = [(day(-5), '05')]
        code, data, _ = self.run_main(jra, ['--mode', 'confirm', '--start', '00:00', '--until', '23:59', '--interval', '0'],
                                      races={'days': [{'date': day(-5), 'venues': ['東京']}], 'horses': []})
        self.assertEqual(code, 0)
        self.assertEqual(len(data['horses']), 12)
        self.assertFalse(any(c.startswith('pw01drl10') for c in jra.requests))

    def test_stale_club_horse_rechecked_on_thursday(self):
        """木曜: 90日以上中央に載っていなかったクラブ馬は馬のページで名義を確かめる（売却→地方→中央に戻った馬を外す）"""
        jra = FakeJRA([{'date': day(2), 'venue_code': '05', 'r': 1, 'umaban': False,
                        'horses': [('2021000001', 'モドッタウマ', '山田 太郎氏', ''), ('2021000002', 'キュウヨウウマ', CARROT, ''),
                                   ('2021000003', 'ツヅケテウマ', CARROT, ''), ('2021000004', 'ハジメテウマ', CARROT, '')]}])
        json.dump({'2021000001': day(-100), '2021000002': day(-120), '2021000003': day(-30)}, open(fr.SEEN, 'w'))
        cache = {'2021000001': 'carrot', '2021000002': 'carrot', '2021000003': 'carrot', '2021000004': 'carrot'}
        code, data, cache = self.run_main(jra, [], cache=cache)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(h['name'] for h in data['horses']), ['キュウヨウウマ', 'ツヅケテウマ', 'ハジメテウマ'])
        self.assertEqual(cache['2021000001'], '')
        self.assertEqual(sorted(c for c in jra.requests if c.startswith('pw01dud00')), ['pw01dud002021000001/AA', 'pw01dud002021000002/AA'])
        seen = json.load(open(fr.SEEN))
        self.assertEqual(seen, {'2021000002': day(2), '2021000003': day(2), '2021000004': day(2)})   # クラブ馬だけ・今回の日付
        self.assertIn('モドッタウマ', self.log)   # 名義が変わったことをログに出す

    def test_summary(self):
        """Actions の要約にクラブ別の頭数が出る"""
        jra = FakeJRA([{'date': day(1), 'venue_code': '05', 'r': 1, 'umaban': True, 'horses': [('2021000001', 'クラブウマ', CARROT, '')]}])
        self.run_main(jra, [], summary=True)
        s = open(os.path.join(self.tmp.name, 'summary.md'), encoding='utf-8').read()
        self.assertIn('キャロットクラブ | 1', s)
        self.assertIn('リクエスト数', s)


class TestFetcherRetry(unittest.TestCase):
    def test_retry_on_broken_read(self):
        """本文を読んでいる途中の接続切れ（ConnectionResetError・IncompleteRead）も取り直す（10/26〜）"""
        import http.client
        calls = {'n': 0}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                calls['n'] += 1
                if calls['n'] == 1:
                    raise ConnectionResetError(104, 'Connection reset by peer')
                if calls['n'] == 2:
                    raise http.client.IncompleteRead(b'<html>')
                return '<html>読めた</html>'.encode('cp932')
        with mock.patch.object(fr.urllib.request, 'urlopen', lambda *a, **k: Resp()), mock.patch.object(fr.time, 'sleep', lambda s: None), \
                redirect_stdout(io.StringIO()):
            f = fr.Fetcher()
            self.assertIn('読めた', f.get('pw01dli00/F3', post=True))
        self.assertEqual((calls['n'], f.count), (3, 3))

    def test_gives_up_after_three(self):
        with mock.patch.object(fr.urllib.request, 'urlopen', mock.Mock(side_effect=ConnectionResetError(104, 'reset'))), \
                mock.patch.object(fr.time, 'sleep', lambda s: None), redirect_stdout(io.StringIO()):
            f = fr.Fetcher()
            with self.assertRaises(RuntimeError):
                f.get('pw01dli00/F3', post=True)
        self.assertEqual(f.count, 3)


class TestExitCode(unittest.TestCase):
    def test_thursday_waiting(self):
        thu = datetime(2026, 10, 22, 18, 31, tzinfo=JST)
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': {'2026-10-18'}}, thu), 1)
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': {'2026-10-24'}}, thu), 0)     # 取得済み
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': set()}, datetime(2026, 12, 31, 18, 31, tzinfo=JST)), 0)  # 年末年始
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': set()}, datetime(2026, 1, 1, 18, 31, tzinfo=JST)), 0)    # 年始
        # 1/7 の木曜は金杯の次の週末（2027年は 1/9〜11）のふつうの木曜なので失敗にする
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': {'2027-01-04'}}, datetime(2027, 1, 7, 18, 31, tzinfo=JST)), 1)
        # 有馬記念の週の木曜（2026年は 12/24）は、ふつうの週末なので失敗にする（12/11〜。以前は年末年始として外していた）
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': {'2026-12-20'}}, datetime(2026, 12, 24, 18, 31, tzinfo=JST)), 1)
        self.assertEqual(fr.exit_code('confirm', 'waiting', {'known': set()}, datetime(2026, 10, 21, 16, 36, tzinfo=JST)), 0)  # 水曜


if __name__ == '__main__':
    unittest.main()
