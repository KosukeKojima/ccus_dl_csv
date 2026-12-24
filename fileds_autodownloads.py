"""CCUS batch: download all sites locally first, optionally upload to Box afterwards."""
import argparse
import asyncio
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import uuid
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / '.env')
LOGS = BASE / 'logs'
LOGS.mkdir(exist_ok=True)
log = logging.getLogger('ccus_local')
log.setLevel(logging.INFO)
if not log.handlers:
    h = RotatingFileHandler(LOGS / 'ccus_local.log', maxBytes=10*1024*1024, backupCount=5, encoding='utf-8')
    h.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(h)


def parse_display_flag(value):
    """Normalize MySQL BIT(1), TINYINT, bool and textual flags."""
    if value is None:
        return False
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        if len(raw) == 1 and raw[0] in (0, 1):
            return raw[0] == 1
        value = raw.decode('utf-8', errors='replace')
    if isinstance(value, (bool, int)):
        return value == 1
    text = str(value).strip().lower()
    if text in ('true', '1', 'yes', 'on', '有', '表示', '○', '〇'):
        return True
    if text in ('false', '0', 'no', 'off', '', '無', '非表示', '×'):
        return False
    log.warning('Unrecognized display flag: %r (%s)', value, type(value).__name__)
    return False


def sites_from_mysql():
    sql = 'SELECT `現場ID`, `現場名`, `表示` FROM `master_fields`'
    import mysql.connector
    conn = mysql.connector.connect(host=os.getenv('MYSQL_HOST', 'localhost'),
        port=int(os.getenv('MYSQL_PORT', '3306')), user=os.getenv('MYSQL_USER'),
        password=os.getenv('MYSQL_PASSWORD'), database=os.getenv('MYSQL_DATABASE'))
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(sql)
            columns = [col[0] for col in cursor.description]
            if len(columns) < 3:
                raise ValueError('CCUS_SITE_QUERYは3列必要です: 現場ID、現場名、表示。現在: ' + ', '.join(columns))
            rows = cursor.fetchall()
        finally:
            cursor.close()
    finally:
        conn.close()
    result = {}
    for row in rows:
        sid = str(row[0]).strip()
        if not re.fullmatch(r'[0-9]+', sid):
            raise ValueError(f'不正な現場ID: {sid}')
        name = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ''
        flag = row[2]
        checked = parse_display_flag(flag)
        log.info('site=%s display_raw=%r display_type=%s checked=%s', sid, flag, type(flag).__name__, checked)
        result[sid] = (name, checked)
    return result


def validate_month(month):
    if not re.fullmatch(r'[0-9]{6}', month) or not 1 <= int(month[4:]) <= 12:
        raise ValueError('年月はYYYYMM形式で指定してください')


def download_one(site_id, month, kind, output_dir, wait_seconds, headless):
    script = BASE / ('monthly_dl.py' if kind == 'monthly' else 'calender_dl.py')
    if not script.is_file():
        raise FileNotFoundError(f'必要なスクリプトがありません: {script}')
    output_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(script), '--site-id', site_id, '--month', month,
           '--wait-seconds', str(wait_seconds), '--output-dir', str(output_dir)]
    if headless:
        cmd.append('--headless')
    env = os.environ.copy()
    env.update(PYTHONIOENCODING='utf-8', PYTHONUTF8='1')
    p = subprocess.run(cmd, cwd=BASE, env=env, capture_output=True, text=True,
                       encoding='utf-8', errors='replace', timeout=wait_seconds * 2 + 180)
    result = None
    for line in reversed(p.stdout.splitlines()):
        if line.startswith('RESULT_JSON='):
            result = json.loads(line[len('RESULT_JSON='):])
            break
    if p.returncode or not result or not result.get('success'):
        raise RuntimeError((result or {}).get('message') or p.stderr[-600:] or 'ダウンロードに失敗しました')
    reported = result.get('file_path')
    if not reported:
        raise RuntimeError('RESULT_JSONにfile_pathがありません')
    path = Path(reported).expanduser()
    if not path.is_absolute():
        path = BASE / path
    path = path.resolve()
    if not path.is_file() or not path.is_relative_to(output_dir.resolve()):
        raise RuntimeError(f'保存ファイルが見つからないか、指定フォルダ外です: {path}')
    return path


async def upload_after_download(files, month, box_folder_id, report):
    """Uses existing Box modules; does not re-download files."""
    from main import get_box_ccg_token
    from box_folder import ensure_month_folder
    from box_upload import upload_to_box
    from mysql_history import record_box_result
    token, expires = await get_box_ccg_token()
    folder = await ensure_month_folder(box_folder_id, month, token)
    import time
    outcomes = []
    for site_id, kind, path in files:
        if time.monotonic() >= expires:
            token, expires = await get_box_ccg_token()
        result = await upload_to_box(path, folder['id'], token)
        history_id = await asyncio.to_thread(record_box_result,
            request_id=uuid.uuid4().hex[:12], site_id=site_id, month=month,
            file_type=kind, box_result=result)
        outcomes.append((site_id, kind, result, history_id))
        report(f'Box保存: {site_id} / {kind} / {result.get("action")}')
    return outcomes


def run_batch(ids, month, dest, wait_seconds, headless, upload_box, box_folder_id, report=print):
    validate_month(month)
    root = Path(dest).expanduser().resolve() / month
    root.mkdir(parents=True, exist_ok=True)
    downloaded, errors = [], []
    for index, sid in enumerate(ids, 1):
        for kind in ('monthly', 'calendar'):
            report(f'[{index}/{len(ids)}] {sid} {kind} ダウンロード開始')
            # One directory per site and file type avoids filename collisions.
            target = root / sid / kind
            try:
                path = download_one(sid, month, kind, target, wait_seconds, headless)
                downloaded.append((sid, kind, path))
                log.info('downloaded site=%s kind=%s path=%s', sid, kind, path)
                report(f'保存完了: {path}')
            except Exception as exc:
                errors.append(f'{sid} {kind}: {exc}')
                log.exception('download failed site=%s kind=%s', sid, kind)
                report(f'エラー: {sid} {kind}: {exc}')
    report(f'ローカル保存終了: {len(downloaded)}ファイル / エラー{len(errors)}件')
    if upload_box:
        if errors:
            report('ダウンロード失敗があるためBox保存は実行しません。')
        elif not box_folder_id or not str(box_folder_id).isdigit():
            errors.append('Box親フォルダIDが未設定または不正です')
            report(errors[-1])
        else:
            try:
                report('全現場のダウンロード完了。Box保存を開始します。')
                asyncio.run(upload_after_download(downloaded, month, str(box_folder_id), report))
            except Exception as exc:
                errors.append(f'Box保存: {exc}')
                log.exception('Box upload failed')
                report(errors[-1])
    report(f'処理終了: ローカル保存先 {root} / エラー{len(errors)}件')
    return len(errors)


def gui(args):
    root = tk.Tk()
    root.title('CCUS 全現場ダウンロード (ローカル優先)')
    root.geometry('750x650')
    frame = ttk.Frame(root, padding=12)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='対象年月 YYYYMM').pack(anchor='w')
    month_var = tk.StringVar(value=args.month or '')
    ttk.Entry(frame, textvariable=month_var).pack(anchor='w')
    ttk.Label(frame, text='PC保存先 (この下にYYYYMMフォルダを作成)').pack(anchor='w', pady=(8, 0))
    dest_var = tk.StringVar(value=args.output_dir)
    dest_row = ttk.Frame(frame)
    dest_row.pack(fill='x')
    ttk.Entry(dest_row, textvariable=dest_var).pack(side='left', fill='x', expand=True)
    ttk.Button(dest_row, text='参照', command=lambda: dest_var.set(filedialog.askdirectory() or dest_var.get())).pack(side='left')
    box_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(frame, text='全現場のダウンロード成功後にBoxへ保存', variable=box_var).pack(anchor='w', pady=6)
    ttk.Label(frame, text='現場名 (現場ID)').pack(anchor='w')
    outer = ttk.Frame(frame)
    outer.pack(fill='both', expand=True)
    canvas = tk.Canvas(outer, height=250)
    scroll = ttk.Scrollbar(outer, command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    scroll.pack(side='right', fill='y')
    canvas.pack(side='left', fill='both', expand=True)
    inner = ttk.Frame(canvas)
    window = canvas.create_window((0, 0), window=inner, anchor='nw')
    inner.bind('<Configure>', lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
    canvas.bind('<Configure>', lambda e: canvas.itemconfigure(window, width=e.width))
    checks = {}
    events = queue.Queue()
    running = False
    output = tk.Text(frame, height=9, state='disabled')
    def display(text):
        output.configure(state='normal')
        output.insert('end', text + '\n')
        output.see('end')
        output.configure(state='disabled')
    def reload_sites():
        try:
            sites = sites_from_mysql()
        except Exception as exc:
            log.exception('MySQL retrieval failed')
            messagebox.showerror('現場取得エラー', str(exc))
            return
        for widget in inner.winfo_children():
            widget.destroy()
        checks.clear()
        for sid, (name, checked) in sites.items():
            var = tk.BooleanVar(value=checked)
            ttk.Checkbutton(inner, text=f'{name or "現場名未設定"} ({sid})', variable=var).pack(anchor='w')
            checks[sid] = var
        display(f'{len(sites)}件の現場を取得しました（初期チェック: {sum(v.get() for v in checks.values())}件）')
    buttons = ttk.Frame(frame)
    buttons.pack(fill='x', pady=6)
    ttk.Button(buttons, text='再取得', command=reload_sites).pack(side='left')
    ttk.Button(buttons, text='全選択', command=lambda: [v.set(True) for v in checks.values()]).pack(side='left')
    ttk.Button(buttons, text='選択解除', command=lambda: [v.set(False) for v in checks.values()]).pack(side='left')
    ttk.Label(frame, text='進捗・エラー').pack(anchor='w')
    output.pack(fill='both', expand=True)
    def start():
        nonlocal running
        if running:
            return
        ids = [sid for sid, var in checks.items() if var.get()]
        try:
            validate_month(month_var.get().strip())
            if not ids:
                raise ValueError('現場を選択してください')
            if not dest_var.get().strip():
                raise ValueError('保存先を指定してください')
        except ValueError as exc:
            messagebox.showwarning('入力エラー', str(exc))
            return
        running = True
        launch.configure(state='disabled')
        month, dest, box = month_var.get().strip(), dest_var.get().strip(), box_var.get()
        def worker():
            try:
                run_batch(ids, month, dest, args.wait_seconds, args.headless,
                          box, args.box_folder_id, lambda msg: events.put(('log', msg)))
            except Exception as exc:
                log.exception('batch error')
                events.put(('log', f'予期しないエラー: {exc}'))
            finally:
                events.put(('done', ''))
        threading.Thread(target=worker, daemon=True).start()
    launch = ttk.Button(frame, text='ダウンロード開始', command=start)
    launch.pack(pady=8)
    def poll():
        nonlocal running
        try:
            while True:
                kind, text = events.get_nowait()
                if kind == 'done':
                    running = False
                    launch.configure(state='normal')
                else:
                    display(text)
        except queue.Empty:
            pass
        root.after(100, poll)
    root.after(100, poll)
    root.after(150, reload_sites)
    root.mainloop()


def main():
    p = argparse.ArgumentParser(description='CCUS全現場ローカル保存、完了後Box保存（任意）')
    p.add_argument('--cli', action='store_true')
    p.add_argument('--month')
    p.add_argument('--site-ids', nargs='+')
    p.add_argument('--all-sites', action='store_true')
    p.add_argument('--output-dir', default=os.getenv('CCUS_LOCAL_OUTPUT_DIR', str(BASE / 'downloads')))
    p.add_argument('--upload-box', action='store_true')
    p.add_argument('--box-folder-id', default=os.getenv('BOX_FOLDER_ID'))
    p.add_argument('--headless', action='store_true')
    p.add_argument('--wait-seconds', type=int, default=180)
    args = p.parse_args()
    if not 1 <= args.wait_seconds <= 900:
        p.error('--wait-secondsは1～900です')
    if not args.cli:
        gui(args)
        return
    if not args.month or bool(args.site_ids) == bool(args.all_sites):
        p.error('--monthと、--site-idsまたは--all-sitesのどちらか一方が必要です')
    try:
        ids = list(sites_from_mysql()) if args.all_sites else list(dict.fromkeys(args.site_ids))
        if not ids or any(not re.fullmatch(r'[0-9]+', sid) for sid in ids):
            raise ValueError('現場IDは数字のみで指定してください')
        errors = run_batch(ids, args.month, args.output_dir, args.wait_seconds,
                           args.headless, args.upload_box, args.box_folder_id)
    except Exception as exc:
        log.exception('CLI error')
        p.exit(2, f'エラー: {exc}\n')
    p.exit(1 if errors else 0)

if __name__ == '__main__':
    main()
