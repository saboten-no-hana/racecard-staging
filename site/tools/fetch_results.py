"""JRA のレース結果からクラブ馬の着順などを集めて data/results.json を更新する（結果カード用、10/24〜）。

設計（ナレッジ「08 結果カード」、10/24 決定）:
- 読むのは競馬場ごとの「全レースまとめ」（pw01ses01…）だけ。1回1リクエストで、その開催の終わったレースがすべて載っている。
  まとめのリンクは同じ日の中で変わらないので、最初に 結果トップ（1）→ 開催のページ（クラブ馬の出る場だけ、最大3）を読む
- クラブ馬の出るレースだけ、発走の18分後に読み始める（10/25 の試しの結果から。最初は13分後だった）。全頭の結果（タイム・推定上り）がそろっていなければ3分おきに読み直し、
  発走の40分後であきらめる（19時の仕上げで拾う）。上位5頭だけが先に載る段階では完了にしない
- races.json に今日の開催がない日は JRA に1回もアクセスしない
- 結果が取れるたびに results.json を書き、--push の時は1レースごとにコミットして push する（10/24、私の指定）。
  Pages の反映は1時間に10回までの目安があるので、1時間に8回を超えそうな時は次の機会にまとめる（終わる時の1回は残さず push）
- 1開催日のリクエスト数の見込み: 40〜50（結果トップ・開催のページ 最大7＋クラブ馬の出るレース30〜35＋読み直し数回。回が変わるたびに最大4ほど増える）
- 通信エラー（10/26〜）: 1つの読みが失敗しても回ごと止めず3分後に読み直す。3回続けて失敗したらその回は止め、代わりの回を1回だけ
  起動する（15分待ってから読む）。その回も止まったら、予備の定期実行と仕上げに任せる。通常時のリクエスト数は変わらない
- ページの形の確認（12/10〜）: 全レースまとめは取れたのに表の馬の行を読めない時は、読み直さずにその回を止めて失敗にする
  （次の回も起動しない）。どの馬も着順・馬番が空の時、発走 GIVE_UP 分を過ぎたレースが STOP_BLANK 以上あるのにその日の結果が
  1頭も取れなかった時は、取れた分は保存して最後に失敗にする（全場の開催中止でも失敗になる）。リクエストは増えない
- 開催中止（10/26〜）: 同じ場のレースが2つ続けて発走40分後まで何も載らなければ、その回ではその場を読まない（仕上げに任せる）。
  中止の場は結果トップに最後まで載らず、以前はレースごとに読み直しが続いていた（12レースで結果トップ109回の試算 → 1回あたり十数回）

使い方:
  python3 tools/fetch_results.py --auto [--push] [--pending-flag PATH] [--after-error]   その日の残りのレースを取る（10/26〜。午前・午後の区別なし）
      起動から5時間半（ジョブの上限の手前）か、18:00 と「最終レースの発走45分後」の遅い方の、早い方まで（2027年夏の1日7競走は
      最終レースが18:30ごろ）。時間切れで残りがあれば PATH を作る（次の回を起動する合図）
      読み取りの失敗は3分後に読み直し、3回続けて失敗したら止めて PATH に 'error' と書く（次の回は --after-error で、15分待ってから読む。
      その回がまた止まった時は起動しない）。時間切れの時は終わりの時刻まで待ってから引き継ぐ（0時台に起動しても朝まで待つ）。
      その日の最後の回で、そろっていないレースが残れば PATH に 'final' と書く（19:07 まで待つ仕上げの回を起動する合図、10/26〜）
  python3 tools/fetch_results.py --until 13:00 [--push]                  終わりの時刻を指定して取る（テスト・手動用）
  python3 tools/fetch_results.py --final [--push]                                仕上げ（まだそろっていないレースの場だけ1回ずつ読む）
  python3 tools/fetch_results.py --final --date 2026-10-25 [--push]              日付を指定して仕上げ（定期実行が来なかった日の取り直し）
  python3 tools/fetch_results.py --final --start 19:07 [--push]                  その時刻まで待ってから仕上げ（その日の最後の --auto の回が起動する。10/26〜）
仕上げは、日付を指定しない時は「その日」の分。正午より前に動いた時は前の日の分とみなす（10/25 の 19:07 の定期実行は
4時間遅れて 23:15 に起動した。日付をまたぐと何も取らずに終わってしまうため）
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fetch_races import Fetcher, JST, VENUES, DATA, OUT as RACES, PageFormatError, check_page   # noqa: E402

RESULTS = os.path.join(DATA, 'results.json')
PATH = '/JRADB/accessS.html'
TOP = 'pw01sli00/AF'
START_AFTER = 18     # 発走から何分後に読み始めるか。10/25 の試しで全頭が載るのは平均18分（13〜34分）。13分後だと読み直しがかさんだ（1日68回）
                     # ため、18分後にした（10/25、私が許可。読む回数はほぼ半分、取れるのは平均1分ほど遅れるだけ）
RETRY = 3            # 読み直しの間隔（分）
GIVE_UP = 40         # 発走から何分であきらめるか（あとは仕上げ）
AUTO_SPAN = 330      # --auto の1回の長さ（分）。ジョブの上限（timeout-minutes: 345）の手前で終えて次の回に引き継ぐ
DAY_END = (18, 0)    # --auto で読むのはこの時刻まで（以後は 19:07 の仕上げ）
PUSH_PER_HOUR = 8    # Pages の反映の目安（1時間に10回）より少なめ
MAX_FAILS = 3        # 読み取りがこの回数続けて失敗したら、その回は止める（10/26〜。1回の失敗では止めずに RETRY 分後に読み直す）
AFTER_ERROR_WAIT = 15  # 失敗で止まった回の代わりに起動した回は、この分数だけ待ってから読み始める（すぐ読んでも同じ失敗になりやすいため）
STOP_BLANK = 2       # 同じ場のレースがこの数だけ続けて「発走 GIVE_UP 分後まで何も載らない」なら、その回ではその場を読むのをやめる
                     # （10/26〜。雪・台風で開催中止になった場は結果トップに最後まで載らず、レースごとに読み直しが続いていた。仕上げに任せる）
FINAL_AT = (19, 7)   # その日の最後の回から起動した仕上げの回は、この時刻まで待ってから読む（--final --start、10/26〜）
LAST_RACE_MARGIN = GIVE_UP + 5   # --auto は、最終レースの発走からこの分数までは読む（10/26〜。2027年夏の1日7競走は最終レースが18:30ごろ）
CODE = {v: k for k, v in VENUES.items()}
RACE_FIELDS = ('key', 'horseId', 'name', 'clubId', 'date', 'venue', 'r', 'time', 'raceName', 'grade', 'cls', 'surface', 'dist', 'status')


# ---------------------------------------------------------------- 日付
NEW_GROUP_GAP = 4   # 前の開催日から何日以上あいたら「新しい開催のまとまり」とみなすか（10/26〜。結果カードのページの GROUP_GAP と同じ）


def new_group(last, ymd):
    """ymd が、それまでの最後の開催日 last から NEW_GROUP_GAP 日以上あとなら True（前の開催の結果を消してよい）。
    曜日では決めない（10/26、私の指定）: 以前は開催週（火曜〜翌月曜）で判定していたため、火曜の朝の取得で週末の結果を
    消していた（火〜木の結果カードが全頭「結果待ち」になる）。日付の間隔だけで決めるので、3日間開催の月曜・代替開催の火曜
    （日曜から2日・土曜から3日）は前の土日と同じまとまり、代替の火曜から次の土曜（4日）は別、年末年始の変則日程も同じ規則で扱える"""
    if not last:
        return False
    d = lambda s: datetime.strptime(s, '%Y-%m-%d').date()   # noqa: E731
    return (d(ymd) - d(last)).days >= NEW_GROUP_GAP


# ---------------------------------------------------------------- ページの読み取り
def s_links(html, prefix):
    found = re.findall(r"doAction\('/JRADB/accessS\.html',\s*'(%s[^']*)'\)" % prefix, html)
    found += re.findall(r'CNAME=(%s[^"&\']+)' % prefix, html)
    return list(dict.fromkeys(found))


def _txt(el):
    return re.sub(r'\s+', ' ', el.get_text(' ', strip=True)).strip() if el else ''


def parse_ses(html):
    """全レースまとめ → {R: {'date', 'venue', 'rows': {馬ID: {...}}}}（載っているレースだけ）"""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, 'html.parser')
    out = {}
    for u in soup.select('div.race_result_unit'):
        m = re.search(r'(\d+)', u.get('id') or '')
        if not m:
            continue
        r = int(m.group(1))
        dl = _txt(u.select_one('.date_line .date')) or _txt(u.select_one('.date_line'))
        dm = re.search(r'(\d{4})年(\d+)月(\d+)日.*?\d+回(\S+?)\d+日', dl)
        rows = {}
        for tr in u.select('table.basic tbody tr'):
            a = tr.select_one('td.horse a')
            hm = re.search(r'pw01dud\d{2}(\d{10})', a.get('href', '')) if a else None
            if not hm:
                continue
            g = lambda c: _txt(tr.select_one('td.' + c))   # noqa: E731
            w = tr.select_one('td.waku img')
            wk = re.search(r'枠(\d)', w.get('alt', '')) if w else None
            rows[hm.group(1)] = {
                'finish': g('place'), 'waku': wk.group(1) if wk else '', 'umaban': g('num'), 'sexAge': g('age'),
                'weight': g('weight'), 'jockey': g('jockey'), 'rtime': g('time'), 'margin': g('margin'),
                'corner': '-'.join(li.get_text(strip=True) for li in tr.select('td.corner li')) or g('corner'),
                'last3f': g('f_time'), 'hweight': re.sub(r'\s+', '', g('h_weight')), 'pop': g('pop')}
        for v in rows.values():
            v['runners'] = len(rows)
        out[r] = {'date': f'{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}' if dm else '',
                  'venue': dm.group(4) if dm else '', 'rows': rows}
    return out


def row_done(row):
    """その馬の結果がそろったか。着順が数字の馬は、タイムと推定上りまで（上位5頭だけの段階では空）"""
    f = row.get('finish', '')
    if not f:
        return False
    if not f.isdigit():
        return True   # 中止・失格・取消・除外
    return bool(row.get('rtime') and row.get('last3f'))


# ---------------------------------------------------------------- 本体
class Clock:
    def now(self):
        return datetime.now(JST)

    def sleep(self, sec):
        time.sleep(max(0, sec))


class Run:
    def __init__(self, fetch, clock=None, publish=None, log=print):
        self.f = fetch
        self.clock = clock or Clock()
        self.publish = publish            # 結果が増えた時に呼ぶ（コミットと push）。None なら書くだけ
        self.log = log
        self.pushes = []                  # push した時刻（1時間の回数を数える）
        self.dirty = False
        self.done_at = {}                 # (場, R) → 発走から何分で取れたか
        self.notes = []
        self.target = None                # (対象の日, クラブ馬の出るレース数, 取得済み)
        self.kai_of = {}                  # 場 → 開催のページ（全レースまとめのリンクがまだなかった時に読み直す）
        self.day = None                   # 対象の日（YYYY-MM-DD）
        self.errors = 0                   # 読み取りに失敗した回数（通信エラーなど）
        self.capped = False               # --auto の終わりが時間切れ（ジョブの上限）によるものか
        self.left = 0                     # 終わった時点で、その日のうちにそろっていないレースの数（あきらめた分も含む）
        self.blank = {}                   # 場 → 続けて「何も載らないまま発走 GIVE_UP 分後」になったレースの数
        self._top = None                  # この読みのサイクルで読んだ結果トップ（同じサイクルで二度読まない）
        self.page_error = None            # ページは取れたのに読めなかった（PageFormatError の文。12/10〜）
        self.shape = []                   # 取得は続けたが、ページの作りが変わったと思われる点（最後に失敗にする。12/10〜）

    # ---- データ
    def load(self, today):
        races = {}
        if os.path.exists(RACES):
            with open(RACES, encoding='utf-8') as fp:
                races = json.load(fp)
        self.held = {d['date']: d['venues'] for d in races.get('days', [])}
        self.mine = [h for h in races.get('horses', []) if h.get('date') == today]
        res = {}
        if os.path.exists(RESULTS):
            with open(RESULTS, encoding='utf-8') as fp:
                res = json.load(fp)
        old_h, old_d = res.get('horses', []), res.get('days', [])
        last = max([h['date'] for h in old_h] + [d['date'] for d in old_d], default='')
        if self.mine and new_group(last, today):
            # 新しい開催のまとまりで、今日クラブ馬が走る → 前の開催の結果を消す（それまでは残す。レースのない日は何も消さない）
            self.res, self.days = [], []
            self.log(f'新しい開催のまとまり（前の開催日 {last}）なので、前の結果を消す')
        else:
            self.res, self.days = list(old_h), list(old_d)
        if today in self.held and not any(d['date'] == today for d in self.days):
            self.days.append({'date': today, 'venues': self.held[today]})
            self.days.sort(key=lambda d: d['date'])
        if len(self.res) != len(res.get('horses', [])):
            self.dirty = True
        self.updated = res.get('updated', '')

    def entry(self, h):
        return next((x for x in self.res if x['horseId'] == h['horseId'] and x['date'] == h['date']), None)

    def races(self):
        """今日のクラブ馬の出るレース: {(場, R): {'time': datetime, 'horses': [...]}}"""
        out = {}
        for h in self.mine:
            k = (h['venue'], int(h['r']))
            hh, mm = map(int, (h.get('time') or '23:59').split(':'))
            y, mo, d = map(int, h['date'].split('-'))
            t = self.clock.now().replace(year=y, month=mo, day=d, hour=hh, minute=mm, second=0, microsecond=0)
            out.setdefault(k, {'time': t, 'horses': []})['horses'].append(h)
        return out

    def complete(self, race):
        for h in race['horses']:
            e = self.entry(h)
            if not e or not row_done(e):
                return False
        return True

    def save(self):
        now = self.clock.now()
        doc = {'source': 'JRAホームページ レース結果', 'updated': now.strftime('%Y-%m-%dT%H:%M+09:00'),
               'days': self.days, 'horses': sorted(self.res, key=lambda x: (x['date'], CODE.get(x['venue'], '99'), int(x['r']), x['horseId']))}
        os.makedirs(DATA, exist_ok=True)
        with open(RESULTS, 'w', encoding='utf-8') as fp:
            json.dump(doc, fp, ensure_ascii=False, indent=1)
            fp.write('\n')

    def flush(self, label, force=False):
        """results.json を書き、push する（1時間に PUSH_PER_HOUR 回まで。超えそうなら次の機会にまとめる）"""
        if not self.dirty:
            return
        self.save()
        if not self.publish:
            self.dirty = False
            return
        now = self.clock.now()
        self.pushes = [t for t in self.pushes if (now - t).total_seconds() < 3600]
        if len(self.pushes) >= PUSH_PER_HOUR and not force:
            self.log(f'  push は1時間に{PUSH_PER_HOUR}回まで。次の機会にまとめる')
            return
        if self.publish(label):
            self.pushes.append(now)
            self.dirty = False

    # ---- JRA
    def meetings(self, venues, today):
        """結果トップ → 今日の開催のページ → {場: 全レースまとめの cname}（クラブ馬の出る場だけ）"""
        ymd8 = today.replace('-', '')
        top = self._top = self.f.get(TOP, post=True, path=PATH)
        kai = [c for c in s_links(top, 'pw01srl') if c.split('/')[0].endswith(ymd8)]
        if not s_links(top, 'pw01srl'):
            self.notes.append('結果トップに開催のリンクが1つもない（ページの形式が変わった？）')
        ses = {}
        self.kai_of = {}
        for v in venues:
            c = next((k for k in kai if k[9:11] == CODE.get(v)), None)
            if not c:
                ses[v] = None   # その場のレースがまだ1つも終わっていないと、結果トップに載っていない（10/25 確認）→ 後で読み直す
                continue
            page = self.f.get(c, post=True, path=PATH)
            s = [x for x in s_links(page, 'pw01ses') if x.split('/')[0].endswith(ymd8)]
            if s:
                ses[v] = s[0]
            else:
                ses[v] = None   # まだ1レースも終わっていない時は出ていないかもしれない → 後で開催のページを読み直す
                self.kai_of[v] = c
        return ses

    def read(self, v, ses, races):
        """場 v の全レースまとめを1回読み、クラブ馬の結果を取り込む。新しくそろったレースの一覧を返す"""
        if not ses.get(v):
            ymd8 = self.day.replace('-', '')   # 日付を指定した仕上げでも、その日の開催を探す（10/26 修正。以前は今日の日付）
            c = self.kai_of.get(v)
            if not c:   # 結果トップに まだ載っていなかった場 → トップを読み直す（同じサイクルでは1回だけ。10/26〜）
                if self._top is None:
                    self.f.memo = {}
                    self._top = self.f.get(TOP, post=True, path=PATH)
                c = next((k for k in s_links(self._top, 'pw01srl') if k.split('/')[0].endswith(ymd8) and k[9:11] == CODE.get(v)), None)
                if c:
                    self.kai_of[v] = c
            if c:
                self.f.memo = {}
                page = self.f.get(c, post=True, path=PATH)
                s = [x for x in s_links(page, 'pw01ses') if x.split('/')[0].endswith(ymd8)]
                ses[v] = s[0] if s else None
            if not ses.get(v):
                return []
        self.f.memo = {}
        html = self.f.get(ses[v], post=True, path=PATH)
        got = parse_ses(html)
        self.check(html, got, f'{self.day} {v} の結果の全レースまとめ')
        newly = []
        for (vv, r), race in races.items():
            if vv != v or r not in got:
                continue
            before = self.complete(race)
            rows = got[r]['rows']
            for h in race['horses']:
                row = rows.get(h['horseId'])
                if not row:
                    continue
                e = self.entry(h)
                new = {**{k: h.get(k, '') for k in RACE_FIELDS}, **row}
                if e is None:
                    self.res.append(new); self.dirty = True
                elif any(e.get(k) != new.get(k) for k in row):
                    e.update(new); self.dirty = True
            if not before and self.complete(race):
                newly.append(r)
                self.done_at[(v, r)] = int((self.clock.now() - race['time']).total_seconds() // 60)
        return newly

    def shape_note(self, msg):
        if msg not in self.shape:
            self.shape.append(msg)

    def check(self, html, got, where):
        """全レースまとめの形の確認（12/10〜）。表の馬の行を読めなければ PageFormatError、どの馬も着順・馬番が空なら shape に残す"""
        rows = [r for x in got.values() for r in x['rows'].values()]
        try:
            check_page(html, len(rows), where)
        except PageFormatError as e:
            self.page_error = str(e)
            raise
        if len(rows) >= 5:
            for key, label in (('finish', '着順'), ('umaban', '馬番')):
                if not any(r.get(key) for r in rows):
                    self.shape_note(f'{where}: どの馬も{label}が読めない（ページの作りが変わった可能性）')
            if not any(x['date'] and x['venue'] for x in got.values()):
                self.shape_note(f'{where}: どのレースも日付・場名が読めない（ページの作りが変わった可能性）')

    def check_nothing(self, races):
        """発走 GIVE_UP 分を過ぎたレースが STOP_BLANK 以上あるのに、その日のクラブ馬の結果が1頭も取れていなければ shape に残す（12/10〜）。
        結果トップ・開催のページの作りが変わって全レースまとめにたどり着けない時は、読み直しのあとあきらめて正常に終わっていた"""
        now = self.clock.now()
        past = [k for k, r in races.items() if now - r['time'] >= timedelta(minutes=GIVE_UP)]
        if len(past) >= STOP_BLANK and not any(self.entry(h) for r in races.values() for h in r['horses']):
            self.shape_note(f'{self.day}: 発走{GIVE_UP}分を過ぎたレースが{len(past)}あるのに、結果が1頭も取れなかった'
                            '（ページの作りの変更か、全場の開催中止の可能性）')

    def run(self, until=None, final=False, date=None, auto_start=None):
        """auto_start: --auto の時の起動時刻。終わりの時刻はレースの一覧を読んでから auto_until() で決める（until は使わない）"""
        now = self.clock.now(); today = now.date().isoformat()
        if final and not date and now.hour < 12:
            date = (now.date() - timedelta(days=1)).isoformat()   # 仕上げが日付をまたいで動いた時は前の日の分
        if date:
            if not final:
                raise ValueError('日付の指定は仕上げ（--final）の時だけ')
            today = date
            self.log(f'{date} の分を取る（仕上げ）')
        self.day = today
        self.load(today)
        races = self.races()
        if not races:
            self.log(f'{today}: クラブ馬の出るレースがない（JRA にはアクセスしない）')
            self.target = (today, 0, 0)
            self.flush('結果を整理')
            return {'pending': 0}
        pending = {k: v for k, v in races.items() if not self.complete(v)}
        self.log(f'{today}: クラブ馬の出るレース {len(races)}（まだ {len(pending)}）')
        self.target = (today, len(races), len(races) - len(pending))
        if not pending:
            self.flush('結果を整理')
            return {'pending': 0}
        venues = sorted({v for v, _ in pending}, key=lambda v: CODE.get(v, '99'))
        if auto_start and not final:
            until, self.capped = auto_until(auto_start, max(r['time'] for r in races.values()))
            self.log(f'{until:%H:%M} まで（{"時間切れなら次の回に引き継ぐ" if self.capped else "あとは仕上げ"}）')
        if final:
            ses = self.meetings(venues, today)
            for v in venues:
                try:
                    newly = self.read(v, ses, pending)
                except Exception as e:   # 1つの場が読めなくても、ほかの場は読む（10/26〜）
                    self.errors += 1
                    self.notes.append(f'仕上げで {v} を読めなかった: {e!r}')
                    continue
                if newly:
                    self.log(f'  {v} {"・".join(f"{r}R" for r in sorted(newly))} を取得（仕上げ）')
            self.flush('結果を更新（仕上げ）', force=True)
            left = [k for k, v in pending.items() if not self.complete(v)]
            if left:
                self.notes.append('仕上げでもそろわなかった: ' + '、'.join(f'{v}{r}R' for v, r in sorted(left)))
            self.left = len(left)
            self.check_nothing(races)
            return {'pending': len(left)}
        next_try = {k: v['time'] + timedelta(minutes=START_AFTER) for k, v in pending.items()}
        ses, fails = None, 0
        while pending:
            now = self.clock.now()
            due = [k for k, t in next_try.items() if t <= now]
            if not due:
                wake = min(next_try.values())
                if until and wake > until:
                    if self.capped and until > now:
                        # 時間切れで次の回に引き継ぐ時は、終わりの時刻まで待ってから引き継ぐ（10/26〜。0時台に起動した回が
                        # 最初のレースまで待てずにすぐ次の回を起動し、起動が続いてしまわないように）。待つ間は JRA にアクセスしない
                        self.clock.sleep((until - now).total_seconds())
                    break
                self.clock.sleep((wake - now).total_seconds())
                continue
            self._top = None   # 結果トップは1回の読みのサイクルで1回まで
            try:
                if ses is None:
                    ses = self.meetings(venues, today)
                for v in sorted({v for v, _ in due}, key=lambda v: CODE.get(v, '99')):
                    newly = self.read(v, ses, pending)
                    if newly:
                        self.log(f'  {now:%H:%M} {v} {"・".join(f"{r}R" for r in sorted(newly))} を取得')
                        self.flush(f'結果を更新 {v}{"・".join(f"{r}R" for r in sorted(newly))}')
                fails = 0
            except PageFormatError:
                raise   # ページは取れたのに読めない。読み直しても同じなので、その回を止める（12/10〜）
            except Exception as e:
                # 通信エラーなどでこの回の読みが失敗しても、回ごと止めずに RETRY 分後に読み直す（10/26〜。以前はその場で終了し、
                # 次の回も起動しなかった）。MAX_FAILS 回続けて失敗したら止める（ブロックされた時などに読み続けないため）
                fails += 1
                self.errors += 1
                self.notes.append(f'{now:%H:%M} 読み取りに失敗（{fails}回続けて）: {e!r}')
                self.log(f'  {now:%H:%M} 読み取りに失敗（{fails}回続けて）: {e!r}')
                if fails >= MAX_FAILS:
                    raise
            now = self.clock.now()
            for k in sorted(pending, key=lambda k: pending[k]['time']):
                if k not in pending:
                    continue   # 下でその場ごと打ち切った
                if self.complete(pending[k]):
                    self.blank[k[0]] = 0
                    del pending[k]; del next_try[k]
                elif next_try[k] <= now:
                    if now - pending[k]['time'] >= timedelta(minutes=GIVE_UP):
                        self.notes.append(f'{k[0]}{k[1]}R: 発走{GIVE_UP}分後までにそろわなかった（仕上げで拾う）')
                        nothing = all(self.entry(h) is None for h in pending[k]['horses'])   # 上位5頭の段階も含めて何も載らなかった
                        self.blank[k[0]] = self.blank.get(k[0], 0) + 1 if nothing else 0
                        del pending[k]; del next_try[k]
                        if self.blank[k[0]] >= STOP_BLANK:
                            # 開催中止などで、その場の結果が載らない。この回ではその場を読むのをやめる（10/26〜）
                            rest = sorted(x for x in pending if x[0] == k[0])
                            for x in rest:
                                del pending[x]; del next_try[x]
                            self.notes.append(f'{k[0]}: {STOP_BLANK}レース続けて結果が何も載らないので、この回ではこの場を読まない（開催中止？）'
                                              + (f'。残り {"・".join(f"{r}R" for _, r in rest)} は仕上げで拾う' if rest else ''))
                    else:
                        next_try[k] = now + timedelta(minutes=RETRY)
            if self.dirty:
                self.flush('結果を更新')
        self.flush('結果を更新', force=True)
        # その日のうちにそろわなかったレース（発走40分後であきらめた分と、まだ読む前の分）。最後の回なら仕上げの回を起動する合図になる
        self.left = sum(1 for r in races.values() if not self.complete(r))
        self.check_nothing(races)
        return {'pending': len(pending)}


# ---------------------------------------------------------------- git
def git_publish(label):
    """data/results.json だけをコミットして push（出馬表の取得とぶつかったら取り直して最大3回）"""
    def git(*a, check=True):
        return subprocess.run(['git', *a], capture_output=True, text=True, check=check)
    git('add', 'data/results.json')
    if git('diff', '--cached', '--quiet', check=False).returncode != 0:
        git('commit', '-q', '-m', f'{label} {datetime.now(JST):%m/%d %H:%M}')
    # 前に push できなかったコミットが残っていれば、中身が変わっていなくても送る（10/26〜。以前は「差分なし＝成功」と
    # みなしていたため、push に失敗したコミットが送られないままジョブが終わることがあった）
    if git('rev-list', '--count', 'origin/main..HEAD', check=False).stdout.strip() == '0':
        return True
    for i in range(3):
        if git('pull', '--rebase', '-q', 'origin', 'main', check=False).returncode != 0:
            git('rebase', '--abort', check=False)   # 取り込みに失敗した時は途中の状態を残さない（次の git 操作が止まるため）
        elif git('push', '-q', 'origin', 'HEAD:main', check=False).returncode == 0:
            return True
        time.sleep(5 * (i + 1))
    print('::warning::results.json の push に失敗（次の機会にまとめる）', flush=True)
    return False


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv[:-1] else default


def auto_until(start, last=None):
    """--auto の終わりの時刻と、それが時間切れ（ジョブの上限）によるものか。
    start は起動時刻（代わりの回が15分待つ前の時刻。待った分もジョブの上限に入るため。10/26 修正）。
    終わりは 18:00 か「最終レース last の発走＋LAST_RACE_MARGIN 分」の遅い方（10/26〜。2027年夏の1日7競走は最終レースが18:30ごろ）。
    ふだんの日は最終レースが16時台なので 18:00 のまま。終わりを過ぎてからの起動は読める分だけ読んで終わる"""
    end = start.replace(hour=DAY_END[0], minute=DAY_END[1], second=0, microsecond=0)
    if last:
        end = max(end, last + timedelta(minutes=LAST_RACE_MARGIN))
    cap = start + timedelta(minutes=AUTO_SPAN)
    return (cap, True) if cap < end else (end, False)


def on_main():
    """main ブランチで動いているか（Actions は GITHUB_REF、手元は今のブランチ名で見る）"""
    ref = os.environ.get('GITHUB_REF')
    if ref:
        return ref == 'refs/heads/main'
    r = subprocess.run(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], capture_output=True, text=True)
    return r.stdout.strip() == 'main'


def next_run(auto, capped, after_error, code, pending, left=0):
    """次の回を起動する合図（--pending-flag のファイルの中身）。起動しない時は None
    - 時間切れ（ジョブの上限）で残りがある → 残りのレース数（次の回はすぐ読み始める）
    - その日の最後の回（時間切れではない）で、そろっていないレースが残った → 'final'（10/26〜。FINAL_AT まで待つ仕上げの回。
      19:07 の定期実行は2〜6時間遅れたり来なかったりするため。全部そろっていれば起動しないので JRA へのアクセスは増えない）
    - 読み取りの失敗が続いて止まった → 'error'（10/26〜。次の回は AFTER_ERROR_WAIT 分待ってから読む）。
      ただし、その代わりに起動した回（--after-error）がまた止まった時は起動しない（失敗の連鎖で読み続けないため。
      あとは予備の定期実行と 19:07 の仕上げに任せる）"""
    if code:
        return 'error' if auto and not after_error else None
    if pending > 0 and (capped or not auto):
        return str(pending)
    if auto and left > 0:
        return 'final'   # その日の最後の回で、そろっていないレースが残った → 19:07 まで待つ仕上げの回（10/26〜。定期実行の遅れを受けない）
    return None


def main():
    clock = Clock()
    until = None
    auto = '--auto' in sys.argv
    start = clock.now()   # 終わりの時刻はこの時刻から数える（代わりの回が待つ15分もジョブの上限に入るため。10/26 修正。以前は待った後から数えていた）
    after_error = '--after-error' in sys.argv
    if after_error and auto:
        print(f'前の回が読み取りの失敗で止まったので、{AFTER_ERROR_WAIT}分待ってから読み始める', flush=True)
        clock.sleep(AFTER_ERROR_WAIT * 60)
    if '--final' in sys.argv and arg('--start'):
        # その日の最後の回から起動した仕上げの回: 指定の時刻まで待つ（10/26〜。待つ間は JRA にアクセスしない）
        h, m = map(int, arg('--start').split(':'))
        at = clock.now().replace(hour=h, minute=m, second=0, microsecond=0)
        if at > clock.now():
            print(f'{at:%H:%M} まで待ってから仕上げ', flush=True)
            clock.sleep((at - clock.now()).total_seconds())
    # --auto の終わりの時刻は Run.run() がレースの一覧を読んでから決める（最終レースの発走に合わせるため）
    if not auto and arg('--until'):
        h, m = map(int, arg('--until').split(':'))
        until = clock.now().replace(hour=h, minute=m, second=0, microsecond=0)
    push = '--push' in sys.argv
    if push and not on_main():
        # main 以外のブランチで動かした時に、そのブランチの中身を main に push しないため（10/26〜）
        print('::warning::main 以外のブランチで動いているので、results.json は push しない', flush=True)
        push = False
    f = Fetcher(arg('--offline'))
    run = Run(f, clock, git_publish if push else None, log=lambda s: print(s, flush=True))
    try:
        date = arg('--date')
        if date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            raise ValueError(f'日付の形が違う: {date}（YYYY-MM-DD）')
        st = run.run(until=until, final='--final' in sys.argv, date=date or None, auto_start=start if auto else None)
        code = 0
        if run.errors and st['pending'] > 0 and '--final' in sys.argv:
            print('::error::仕上げで読めなかった場があり、そろっていないレースが残った', flush=True)
            code = 1
    except Exception as e:   # 読み取りの失敗が続いた時など。取れた分は書いておく
        print(f'::error::結果の取得中にエラー: {e!r}', flush=True)
        run.flush('結果を更新', force=True)
        st, code = {'pending': -1}, 1
    # ページは取れたのに読めなかった時は、代わりの回・仕上げの回を起動しない（読み直しても同じなので。12/10〜）
    nxt = None if run.page_error else next_run(auto, run.capped, after_error, code, st['pending'], run.left)
    if run.page_error:
        print(f'::error::ページの形が変わった可能性があるので止めた（次の回は起動しない）: {run.page_error}', flush=True)
    for n in run.shape:
        print(f'::warning::{n}', flush=True)
    if run.shape and not code:
        print('::error::結果のページに、作りが変わったと思われる点があった（上の警告を参照）。取れた分は保存した', flush=True)
        code = 1
    if arg('--pending-flag') and nxt:
        open(arg('--pending-flag'), 'w').write(nxt)
    mins = '、'.join(f'{v}{r}R {m}分' for (v, r), m in sorted(run.done_at.items(), key=lambda kv: (CODE.get(kv[0][0], '99'), kv[0][1])))
    tg = getattr(run, 'target', None)
    if tg:   # 何もしなかった時に「なぜ0か」が分かるように（10/26、日付を指定した取り直しで既にそろっていた時に0と出て分かりにくかった）
        print(f'::notice::対象の日 {tg[0]}／クラブ馬の出るレース {tg[1]}（取得済み {tg[2]}）' + ('／すべて取得済みなので JRA にはアクセスしていない' if tg[1] and tg[1] == tg[2] else ''), flush=True)
    print(f'::notice::リクエスト数 {f.count}／取得したレース {len(run.done_at)}／残り {st["pending"]}', flush=True)
    if mins:
        print(f'::notice::発走から取得までの分数: {mins}', flush=True)
    for n in run.notes:
        print(f'::warning::{n}', flush=True)
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        L = ['## 結果の取得', '', f'- リクエスト数: {f.count}／取得したレース: {len(run.done_at)}／残り: {st["pending"]}']
        if mins:
            L.append(f'- 発走から取得までの分数: {mins}')
        L += [f'- {n}' for n in run.notes]
        if run.page_error:
            L.append(f'- **ページの形が変わった可能性があるので止めた（次の回は起動しない）**: {run.page_error}')
        L += [f'- **ページの形の気づき（最後に失敗にした）**: {n}' for n in run.shape]
        with open(path, 'a', encoding='utf-8') as fp:
            fp.write('\n'.join(L) + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main())
