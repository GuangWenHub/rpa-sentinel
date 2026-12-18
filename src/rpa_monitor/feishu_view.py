"""Read-only local account and roster projection. Never return raw CLI output."""
from __future__ import annotations

import base64
import calendar
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from .config import env

CST = timezone(timedelta(hours=8))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _avatar(url):
    try:
        parts = urlsplit(url)
        if (parts.scheme != 'https' or parts.username or parts.password or parts.port
                or not (parts.hostname or '').endswith(('.feishucdn.com', '.larksuitecdn.com'))):
            return ''
        with build_opener(NoRedirect).open(url, timeout=5) as stream:
            kind = stream.headers.get_content_type()
            photo = stream.read(512 * 1024 + 1)
            if not 0 < len(photo) <= 512 * 1024 or kind not in ('image/jpeg', 'image/png', 'image/webp'):
                return ''
            return 'data:' + kind + ';base64,' + base64.b64encode(photo).decode('ascii')
    except Exception:
        return ''


def _command():
    configured = Path(env('LARK_CLI_PS1'))
    if configured.is_file() and configured.suffix.lower() == '.ps1':
        return ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                '-File', str(configured.resolve())]
    path = shutil.which('lark-cli.cmd') or shutil.which('lark-cli')
    if path:
        return [path]
    return []


def _cli(cmd, *args):
    env_vars = dict(os.environ, LARKSUITE_CLI_NO_UPDATE_NOTIFIER='1', LARKSUITE_CLI_NO_SKILLS_NOTIFIER='1')
    proc = subprocess.run([*cmd, *args], capture_output=True, timeout=30, encoding='utf-8',
                          env=env_vars, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if proc.returncode:
        raise RuntimeError('cli')
    return proc.stdout.strip().lstrip('\ufeff')


def _days(rows, month):
    if not isinstance(rows, list):
        raise ValueError()
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('status') in ('cancelled', 'canceled'):
            continue
        start = row.get('start_time') or {}
        d = start.get('date')
        if not d and start.get('timestamp'):
            d = datetime.fromtimestamp(int(start['timestamp']), CST).date().isoformat()
        if not d or not d.startswith(month + '-'):
            continue
        date.fromisoformat(d)
        title = row.get('summary') or row.get('title') or ''
        if any(k in title for k in ('休息', '休假', '不上班')):
            state = '休息'
        elif any(k in title for k in ('排班', '班次', '上班', '值班', '工作日')):
            state = '上班'
        else:
            continue
        result[d] = state if result.get(d, state) == state else '未知'
    return result


def check_feishu(month):
    if not isinstance(month, str) or not re.fullmatch(r'20\d\d-(?:0[1-9]|1[0-2])', month):
        raise ValueError('month')
    out = dict(month=month, days={}, version='', avatar='', name='', calendar='飞书排班日历', error='')
    cmd = _command()
    if not cmd:
        return {**out, 'error': '未找到飞书 CLI。请安装 lark-cli 或检查 .env 中的 LARK_CLI_PS1。'}
    error = '飞书 CLI 启动失败，请检查安装和版本。'
    try:
        version = re.search(r'\bv?(\d+\.\d+\.\d+[a-zA-Z0-9.-]*)', _cli(cmd, '--version'))
        if not version:
            raise ValueError()
        out['version'] = version.group(1)
        error = '无法核验飞书登录，请检查当前用户授权或网络。'
        profile = json.loads(_cli(cmd, 'contact', '+get-user', '--as', 'user', '--format', 'json'))
        if profile.get('ok') is False or profile.get('identity', 'user') != 'user':
            raise ValueError()
        user = profile['data']['user']
        if not user.get('open_id') or not user.get('name'):
            raise ValueError()
        out['name'] = str(user['name'])[:80]
        out['avatar'] = _avatar(user.get('avatar_thumb') or user.get('avatar_url') or '')
        cal = env('YINGDAO_ROSTER_CALENDAR_ID')
        if not re.fullmatch(r'[a-zA-Z0-9_.@+\-]{1,256}', cal) or cal.startswith('-'):
            return {**out, 'error': '排班日历未配置或格式有误，请检查 .env 中的 YINGDAO_ROSTER_CALENDAR_ID。'}
        first = date.fromisoformat(month + '-01')
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        error = '排班读取失败，请检查飞书日历授权、日历 ID 和网络。'
        raw = json.loads(_cli(cmd, 'calendar', '+agenda', '--as', 'user', '--calendar-id', cal,
                              '--start', first.isoformat(), '--end', last.isoformat(), '--format', 'json'))
        if raw.get('ok') is False or raw.get('has_more'):
            raise ValueError()
        data = raw['data']
        if isinstance(data, dict):
            if data.get('has_more'):
                raise ValueError('incomplete')
            data = data.get('events', data.get('items'))
        out['days'] = _days(data, month)
    except Exception:
        out['error'] = error
    return out
