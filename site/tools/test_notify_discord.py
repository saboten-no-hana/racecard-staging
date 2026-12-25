"""tools/notify_discord.py のテスト（GitHub の API・Discord にはアクセスしない。偽の応答で動かす）

実行: python3 -m unittest discover -s tools -p 'test_*.py'
実行の情報は、本番で実際にあった失敗・取り消し（11/23 登録抹消の通信エラー、11/24 出馬表の見張りの時間切れ、
12/5 出馬表の通信エラー、12/10 手動の取り消し、土日の結果の取得の順番待ちの置き換え）の形をもとにしている。
"""
import io, json, os, re, sys, unittest, urllib.error
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify_discord as nd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = 'https://discord.com/api/webhooks/123456789012345678/abcDEF_ghi-JKL'


def run(conclusion, name='出馬表の取得', event='schedule', start='2026-11-23T15:20:38Z', end='2026-11-23T21:05:56Z', rid=1):
    return {'id': rid, 'name': name, 'event': event, 'conclusion': conclusion, 'created_at': start,
            'run_started_at': start, 'updated_at': end,
            'html_url': f'https://github.com/saboten-no-hana/racecard/actions/runs/{rid}'}


def job(conclusion, steps=(('出馬表を取得', None),), started=True):
    if not started:
        return {'id': 9, 'name': 'fetch', 'started_at': None, 'conclusion': conclusion, 'steps': []}
    return {'id': 9, 'name': 'fetch', 'started_at': '2026-11-23T15:20:41Z', 'conclusion': conclusion,
            'steps': [{'name': 'Set up job', 'conclusion': 'success'}] +
                     [{'name': n, 'conclusion': c or conclusion} for n, c in steps]}


def notes(*pairs):
    return [(lv, m, 'fetch') for lv, m in pairs]


TIMEOUT = notes(('failure', 'The job has exceeded the maximum execution time of 5h45m0s'),
                ('failure', 'The operation was canceled.'))
MANUAL = notes(('failure', 'The run was canceled by @saboten-no-hana.'), ('failure', 'The operation was canceled.'))
NETERR = notes(('failure', 'Process completed with exit code 1.'), ('failure', '最後まで通信エラーで、一度も取得できなかった')) + \
    notes(*[('warning', "取得中にエラー: RuntimeError('取得できませんでした: pw01dli00/F3')")] * 9)


class ShouldNotify(unittest.TestCase):
    def test_failure(self):
        self.assertEqual(nd.should_notify(run('failure'), [job('failure')], NETERR), (True, 'failure'))

    def test_timeout_is_notified(self):
        """11/24: ジョブの上限時間で打ち切られた見張りは cancelled と表示されるが、知らせる"""
        self.assertEqual(nd.should_notify(run('cancelled'), [job('cancelled')], TIMEOUT), (True, 'timeout'))

    def test_manual_cancel_is_not_notified(self):
        """12/10: 自分で取り消した実行は知らせない"""
        self.assertFalse(nd.should_notify(run('cancelled'), [job('cancelled')], MANUAL)[0])

    def test_replaced_queued_run_is_not_notified(self):
        """土日の結果の取得: 順番待ちのまま新しい待ちに置き換えられた実行（ジョブなし）は知らせない"""
        self.assertFalse(nd.should_notify(run('cancelled', name='結果の取得'), [], [])[0])
        self.assertFalse(nd.should_notify(run('cancelled'), [job('cancelled', started=False)], [])[0])

    def test_success_is_not_notified(self):
        self.assertFalse(nd.should_notify(run('success'), [job('success')], [])[0])

    def test_other_failures(self):
        for c in ('timed_out', 'startup_failure'):
            self.assertTrue(nd.should_notify(run(c), [], [])[0], c)


class BuildMessage(unittest.TestCase):
    def test_timeout_message(self):
        m = nd.build_message(run('cancelled'), [job('cancelled')], TIMEOUT, 'timeout')
        self.assertEqual(m.splitlines(), [
            '⚠️ **出馬表の取得** が時間切れで止まりました（ジョブの上限時間）',
            '11/24（火）00:20 開始・06:05 終了・定期実行',
            '止まった手順: 出馬表を取得',
            '❌ ジョブの上限時間を超えたので打ち切られた',
            'https://github.com/saboten-no-hana/racecard/actions/runs/1',
        ])

    def test_network_error_message(self):
        """同じ注記はまとめて件数を付ける。決まり文句（exit code 1）は載せない。failure を先に"""
        m = nd.build_message(run('failure', event='workflow_dispatch', start='2026-12-05T06:30:29Z', end='2026-12-05T07:34:07Z'),
                             [job('failure')], list(reversed(NETERR)), 'failure')
        lines = m.splitlines()
        self.assertEqual(lines[0], '⚠️ **出馬表の取得** が失敗しました')
        self.assertEqual(lines[1], '12/5（土）15:30 開始・16:34 終了・手動実行（cron-job.org・次の回の起動を含む）')
        self.assertEqual(lines[3], '❌ 最後まで通信エラーで、一度も取得できなかった')
        self.assertEqual(lines[4], "⚠ 取得中にエラー: RuntimeError('取得できませんでした: pw01dli00/F3')（9件）")
        self.assertNotIn('exit code', m)

    def test_across_midnight_shows_both_dates(self):
        m = nd.build_message(run('failure', start='2026-11-23T14:50:00Z', end='2026-11-23T15:10:00Z'), [], [], 'failure')
        self.assertIn('11/23（月）23:50 開始・11/24（火）00:10 終了', m)

    def test_test_prefix_and_limit(self):
        many = notes(*[('failure', 'x' * 500 + str(i)) for i in range(20)])
        m = nd.build_message(run('failure'), [job('failure')], many, 'failure', test=True)
        self.assertTrue(m.startswith('【テスト】⚠️'))
        self.assertLessEqual(len(m), nd.LIMIT)
        self.assertTrue(m.endswith('/actions/runs/1'))   # リンクは切らない
        short = notes(*[('failure', f'エラー{i}') for i in range(20)])
        self.assertIn('ほか 12 件', nd.build_message(run('failure'), [], short, 'failure'))


class FakeResp(io.BytesIO):
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Main(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.env = {'GITHUB_REPOSITORY': 'saboten-no-hana/racecard', 'GITHUB_TOKEN': 't', 'RUN_ID': '1',
                    'DISCORD_WEBHOOK_URL': HOOK, 'DISCORD_USER_ID': '', 'TEST': ''}
        self.data = (run('failure'), [job('failure')], NETERR)

    def urlopen(self, req, timeout=None):
        self.assertEqual(req.full_url, HOOK)
        self.assertNotIn('Python-urllib', req.get_header('User-agent'))
        self.sent.append(json.loads(req.data))
        return FakeResp(b'')

    def go(self, **env):
        e = dict(self.env, **env)
        with mock.patch.dict(os.environ, e, clear=False), \
                mock.patch.object(nd, 'collect', return_value=self.data) as col, \
                mock.patch.object(nd.urllib.request, 'urlopen', side_effect=self.urlopen), \
                redirect_stdout(io.StringIO()) as out:
            nd.main()
        return out.getvalue(), col

    def test_sends_failure(self):
        self.go()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('**出馬表の取得** が失敗しました', self.sent[0]['content'])
        self.assertEqual(self.sent[0]['allowed_mentions'], {'parse': []})   # 注記の中の @ で人を呼ばない

    def test_mention_when_user_id_set(self):
        """12/25〜: DISCORD_USER_ID があれば頭に本人宛てのメンションを付け、その1人だけを呼べるようにする"""
        uid = '123456789012345678'
        self.go(DISCORD_USER_ID=uid)
        c = self.sent[0]['content']
        self.assertTrue(c.startswith(f'<@{uid}> ⚠️ **出馬表の取得** が失敗しました'))
        self.assertEqual(self.sent[0]['allowed_mentions'], {'parse': [], 'users': [uid]})

    def test_mention_on_test_send(self):
        uid = '123456789012345678'
        self.go(TEST='1', RUN_ID='', DISCORD_USER_ID=uid)
        self.assertTrue(self.sent[0]['content'].startswith(f'<@{uid}> ✅'))
        self.assertIn('メンション', self.sent[0]['content'])
        self.assertEqual(self.sent[0]['allowed_mentions']['users'], [uid])

    def test_no_mention_without_user_id(self):
        self.go(DISCORD_USER_ID='')
        self.assertNotIn('<@', self.sent[0]['content'])
        self.assertNotIn('users', self.sent[0]['allowed_mentions'])

    def test_bad_user_id_still_sends_without_mention(self):
        """ユーザー名など数字でない値を入れてしまっても、通知そのものは届ける（値はログに出さない）"""
        out, _ = self.go(DISCORD_USER_ID='saboten_no_hana')
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('<@', self.sent[0]['content'])
        self.assertNotIn('saboten_no_hana', out)
        self.assertIn('メンションを付けずに送る', out)

    def test_long_message_with_mention_fits(self):
        uid = '123456789012345678901'
        self.data = (run('failure'), [job('failure')], notes(*[('failure', 'x' * 500 + str(i)) for i in range(20)]))
        self.go(DISCORD_USER_ID=uid)
        c = self.sent[0]['content']
        self.assertLessEqual(len(c), nd.LIMIT)
        self.assertTrue(c.endswith('/actions/runs/1'))

    def test_no_webhook_does_nothing(self):
        out, col = self.go(DISCORD_WEBHOOK_URL='')
        self.assertEqual(self.sent, [])
        col.assert_not_called()
        self.assertIn('登録されていない', out)

    def test_bad_webhook_fails_without_printing_it(self):
        with self.assertRaises(SystemExit) as cm:
            self.go(DISCORD_WEBHOOK_URL='https://example.com/secret-value')
        self.assertNotIn('secret-value', str(cm.exception))
        self.assertEqual(self.sent, [])

    def test_not_notified_run_sends_nothing(self):
        self.data = (run('cancelled'), [job('cancelled')], MANUAL)
        self.go()
        self.assertEqual(self.sent, [])

    def test_test_send_without_run(self):
        _, col = self.go(TEST='1', RUN_ID='')
        col.assert_not_called()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('通知のテスト', self.sent[0]['content'])

    def test_test_send_with_run_sends_even_if_not_notified(self):
        self.data = (run('success'), [job('success')], [])
        self.go(TEST='1')
        self.assertTrue(self.sent[0]['content'].startswith('【テスト】'))

    def test_rate_limited_then_sent(self):
        calls = []

        def urlopen(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(HOOK, 429, 'Too Many', {}, io.BytesIO(b'{"retry_after": 0.01}'))
            return self.urlopen(req)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(nd, 'collect', return_value=self.data), \
                mock.patch.object(nd.urllib.request, 'urlopen', side_effect=urlopen), redirect_stdout(io.StringIO()):
            nd.main()
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.sent), 1)

    def test_http_error_fails(self):
        def urlopen(req, timeout=None):
            raise urllib.error.HTTPError(HOOK, 404, 'Unknown Webhook', {}, io.BytesIO(b'{}'))
        with mock.patch.dict(os.environ, self.env), mock.patch.object(nd, 'collect', return_value=self.data), \
                mock.patch.object(nd.urllib.request, 'urlopen', side_effect=urlopen), redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                nd.main()
        self.assertIn('404', str(cm.exception))
        self.assertNotIn(HOOK, str(cm.exception))


class Workflow(unittest.TestCase):
    def test_watched_workflow_names_exist(self):
        """notify-failure.yml の workflows: の名前が、実際のワークフローの name: と一致している（名前を変えると通知が止まるため）"""
        wf = os.path.join(ROOT, '.github', 'workflows')
        names = set()
        for f in os.listdir(wf):
            with open(os.path.join(wf, f), encoding='utf-8') as fh:
                m = re.search(r'^name:\s*(.+?)\s*$', fh.read(), re.M)
            names.add(m.group(1))
        with open(os.path.join(wf, 'notify-failure.yml'), encoding='utf-8') as fh:
            src = fh.read()
        watched = [w.strip() for w in re.search(r'workflows:\s*\[(.+?)\]', src).group(1).split(',')]
        self.assertEqual(sorted(watched), sorted(['出馬表の取得', '結果の取得', '登録抹消・競走馬登録の取得', 'テスト']))
        for w in watched:
            self.assertIn(w, names)


if __name__ == '__main__':
    unittest.main()
