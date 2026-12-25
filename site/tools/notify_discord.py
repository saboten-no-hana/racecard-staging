"""取得・テストのワークフローが失敗した時に、Discord のチャンネルへ知らせる（12/10〜、.github/workflows/notify-failure.yml から動く）。

GitHub からのメールに加えて、スマホの Discord に通知が届くようにするためのもの。JRA にはアクセスしない。
送り先は Discord の Webhook の URL。秘密の値なので、リポジトリの Secrets（DISCORD_WEBHOOK_URL）だけに置き、
コードやログには書かない。登録されていなければ何もせず正常終了する（Secrets を登録する前・フォークでも失敗にしない）。
Secrets の DISCORD_USER_ID（Discord のユーザーID、数字）があれば、メッセージの頭にその人宛てのメンションを付ける（12/25〜）。
iPhone の Discord は、普通のメッセージではアプリのアイコンにバッジが付かず、自分宛てのメンションなら付くため。
メンションで呼ぶのはこの1人だけ（注記の中の @ では誰も呼ばない）。

知らせるかどうか（失敗した実行の結論 conclusion で決める）:
  failure・timed_out・startup_failure → 知らせる
  cancelled → ジョブの上限時間で打ち切られた時だけ知らせる（11/24 の出馬表の見張りがこれ。GitHub からも失敗のメールが届く）。
              順番待ちの実行が新しい待ちに置き換えられた時（ジョブが始まっていない。土日の結果の取得で毎回ある）と、
              手動で取り消した時（「canceled by @…」）は知らせない
  success など → 知らせない

メッセージ: ワークフロー名・始まった時刻（日本時間）・起動のされ方・エラーの中身（ジョブの注記のうち failure と、
            notice・warning の上位数件）・実行のページのリンク。2000 文字（Discord の上限）に収める。

使い方（ワークフローから。環境変数で渡す）:
  RUN_ID=<実行の id> GITHUB_REPOSITORY=owner/repo GITHUB_TOKEN=… DISCORD_WEBHOOK_URL=… python3 tools/notify_discord.py
  テスト送信（手動実行）: TEST=1 を付ける。RUN_ID があればその実行を（知らせない実行でも）【テスト】として送り、なければ短い確認の文を送る
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
API = 'https://api.github.com'
WEBHOOK_RE = re.compile(r'^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+$')
USER_ID_RE = re.compile(r'^\d{15,21}$')   # Discord のユーザーID（snowflake）
LIMIT = 2000            # Discord のメッセージの文字数の上限
UA = 'racecard-notify (https://github.com/saboten-no-hana/racecard, 1.0)'   # 既定の Python-urllib は Discord に拒まれることがある
WEEK = '月火水木金土日'
# どの実行にも付く決まり文句（中身がないので載せない）
BOILERPLATE = ('Process completed with exit code', 'The operation was canceled', 'The run was canceled by')
TIMEOUT_MARK = 'has exceeded the maximum execution time'
EVENTS = {
    'schedule': '定期実行',
    'workflow_dispatch': '手動実行（cron-job.org・次の回の起動を含む）',
    'push': 'push',
}


def gh(path, token):
    req = urllib.request.Request(API + path, headers={
        'Accept': 'application/vnd.github+json',
        'Authorization': f'Bearer {token}',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': UA,
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def collect(repo, run_id, token):
    """実行の情報と、ジョブごとの注記（[(level, message)]）を集める"""
    run = gh(f'/repos/{repo}/actions/runs/{run_id}', token)
    jobs = gh(f'/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100', token).get('jobs', [])
    notes = []
    for j in jobs:
        if not j.get('started_at') or j.get('conclusion') == 'skipped':
            continue
        try:
            for a in gh(f'/repos/{repo}/check-runs/{j["id"]}/annotations?per_page=100', token):
                notes.append((a.get('annotation_level') or '', (a.get('message') or '').strip(), j.get('name') or ''))
        except urllib.error.HTTPError as e:   # 注記が読めなくても、失敗したことは知らせる
            print(f'注記を読めなかった（ジョブ {j["id"]}）: {e}')
    return run, jobs, notes


def should_notify(run, jobs, notes):
    """(知らせるか, 理由)"""
    c = run.get('conclusion')
    if c in ('failure', 'timed_out', 'startup_failure'):
        return True, c
    if c == 'cancelled':
        if not any(j.get('started_at') and j.get('steps') for j in jobs):
            return False, '順番待ちのまま置き換えられた実行（ジョブが始まっていない）'
        if any(TIMEOUT_MARK in m for _, m, _ in notes):
            return True, 'timeout'
        if any(m.startswith('The run was canceled by') for _, m, _ in notes):
            return False, '手動で取り消した実行'
        return True, 'cancelled'
    return False, f'結論が {c}'


def jst(ts):
    if not ts:
        return ''
    t = datetime.strptime(ts, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).astimezone(JST)
    return f'{t.month}/{t.day}（{WEEK[t.weekday()]}）{t:%H:%M}'


def build_message(run, jobs, notes, reason, test=False, limit=LIMIT):
    name = run.get('name') or run.get('display_title') or 'ワークフロー'
    head = {'timeout': 'が時間切れで止まりました（ジョブの上限時間）',
            'cancelled': 'が途中で止まりました'}.get(reason, 'が失敗しました')
    lines = [f'{"【テスト】" if test else ""}⚠️ **{name}** {head}']
    s, e = jst(run.get('run_started_at') or run.get('created_at')), jst(run.get('updated_at'))
    if s and e and s.split('）')[0] == e.split('）')[0]:
        e = e.split('）')[1]   # 同じ日なら終わりは時刻だけ
    when = f'{s} 開始' + (f'・{e} 終了' if e else '')
    lines.append(f'{when}・{EVENTS.get(run.get("event"), run.get("event") or "")}')
    failed = [s.get('name') for j in jobs for s in (j.get('steps') or []) if s.get('conclusion') in ('failure', 'cancelled')]
    if failed:
        lines.append('止まった手順: ' + '、'.join(dict.fromkeys(failed)))
    # 注記: failure を先に、同じ文は1つにまとめて件数を付ける
    order = {'failure': 0, 'warning': 1, 'notice': 2}
    cnt = Counter((lv, m) for lv, m, _ in notes if m and not m.startswith(BOILERPLATE))
    items = sorted(cnt.items(), key=lambda kv: (order.get(kv[0][0], 3), list(cnt).index(kv[0])))
    for (lv, m), n in items[:8]:
        if TIMEOUT_MARK in m:
            m = 'ジョブの上限時間を超えたので打ち切られた'
        mark = {'failure': '❌', 'warning': '⚠', 'notice': 'ℹ'}.get(lv, '・')
        m = ' '.join(m.split())
        lines.append(f'{mark} {m[:300]}' + (f'（{n}件）' if n > 1 else ''))
    if len(items) > 8:
        lines.append(f'ほか {len(items) - 8} 件')
    url = run.get('html_url') or ''
    body = '\n'.join(lines)
    room = limit - len(url) - 2
    if len(body) > room:
        body = body[:room - 1] + '…'
    return body + '\n' + url


def send(webhook, content, user_id=''):
    if user_id:   # 本人だけをメンションで呼ぶ（バッジを付けるため）。ほかの @ は allowed_mentions で無効にしたまま
        content = f'<@{user_id}> ' + content
        mentions = {'parse': [], 'users': [user_id]}
    else:
        mentions = {'parse': []}
    data = json.dumps({'content': content[:LIMIT], 'allowed_mentions': mentions}).encode()
    for i in range(3):
        req = urllib.request.Request(webhook, data=data, method='POST',
                                     headers={'Content-Type': 'application/json', 'User-Agent': UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                print(f'Discord に送った（{r.status}）')
                return
        except urllib.error.HTTPError as e:
            if e.code == 429 and i < 2:   # 送りすぎ。言われた秒数だけ待って送り直す
                try:
                    wait = float(json.load(e).get('retry_after', 2))
                except Exception:
                    wait = 2
                time.sleep(min(wait, 30))
                continue
            # 応答の本文に URL は含まれないが、念のため状態コードだけ出す
            raise SystemExit(f'::error::Discord への送信に失敗した（HTTP {e.code}）。Webhook が削除されていないか確かめてください')
        except urllib.error.URLError as e:
            if i < 2:
                time.sleep(5)
                continue
            raise SystemExit(f'::error::Discord への送信に失敗した（通信エラー: {e.reason}）')


def main():
    webhook = (os.environ.get('DISCORD_WEBHOOK_URL') or '').strip()
    test = os.environ.get('TEST') == '1'
    if not webhook:
        print('::notice::DISCORD_WEBHOOK_URL が Secrets に登録されていないので、Discord には送らない')
        return
    if not WEBHOOK_RE.match(webhook):
        raise SystemExit('::error::DISCORD_WEBHOOK_URL が Discord の Webhook の URL の形ではない'
                         '（https://discord.com/api/webhooks/… をそのまま登録してください）')
    user_id = (os.environ.get('DISCORD_USER_ID') or '').strip()
    if user_id and not USER_ID_RE.match(user_id):
        # 形が違っても通知そのものは送る（メンションなし）。値はログに出さない
        print('::warning::DISCORD_USER_ID が Discord のユーザーID（15〜21桁の数字）の形ではないので、メンションを付けずに送る')
        user_id = ''
    repo = os.environ['GITHUB_REPOSITORY']
    run_id = (os.environ.get('RUN_ID') or '').strip()
    if test and not run_id:
        now = datetime.now(JST)
        send(webhook, f'✅ 出資馬出走カードメーカーの失敗の通知のテストです（{now.month}/{now.day} {now:%H:%M}）。\n'
                      '取得やテストのワークフローが失敗すると、このチャンネルに知らせます。'
                      + ('\nあなた宛てのメンションを付けています（アプリのアイコンにバッジが付きます）。' if user_id else ''),
             user_id)
        return
    if not run_id.isdigit():
        raise SystemExit('::error::RUN_ID は数字で指定してください')
    run, jobs, notes = collect(repo, run_id, os.environ.get('GITHUB_TOKEN', ''))
    ok, reason = should_notify(run, jobs, notes)
    print(f'{run.get("name")} #{run_id}: 結論 {run.get("conclusion")} → {"知らせる" if ok else "知らせない"}（{reason}）')
    if not ok and not test:
        return
    # メンション（「<@21桁> 」で最大 25 文字）を付ける時は、その分をあけておく
    msg = build_message(run, jobs, notes, reason, test=test, limit=LIMIT - 25 if user_id else LIMIT)
    print(msg)
    send(webhook, msg, user_id)


if __name__ == '__main__':
    main()
