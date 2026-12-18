"""CCUS monthly calendar CSV downloader.
Usage: python calender_dl.py --site-id 00215345401371 --month 202209
Requires .env: LOGIN_URL, LOGIN_ID, LOGIN_PASSWORD
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError

BASE_DIR = Path(__file__).resolve().parent
SCREENSHOT_DIR = BASE_DIR / 'screenshots'

class CCUSError(Exception):
    def __init__(self, code, message, stage, details=None):
        super().__init__(message)
        self.code, self.stage, self.details = code, stage, details or {}

def result(success, code, message, stage, **extra):
    obj = {'success': success, 'error_code': code, 'message': message,
           'stage': stage, 'timestamp': datetime.now().isoformat(timespec='seconds'), **extra}
    print('RESULT_JSON=' + json.dumps(obj, ensure_ascii=True), flush=True)

def click_menu(page, label):
    page.locator('a').filter(has_text=label).click(timeout=30000)

def wait_for_site(page, site_id, wait_seconds):
    boxes = page.get_by_label('', exact=True)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        visible = [i for i in range(boxes.count()) if boxes.nth(i).is_visible()]
        if len(visible) == 1:
            boxes.nth(visible[0]).check()
            return
        if len(visible) > 1:
            raise CCUSError('SITE_AMBIGUOUS', '現場の選択欄が複数あります', 'site_search')
        page.wait_for_timeout(3000)
    raise CCUSError('SITE_NOT_FOUND', f'現場ID {site_id} の選択欄が表示されません', 'site_search')

def wait_until_refresh_disappears(page, wait_seconds):
    """Click status refresh repeatedly until it is no longer visible.

    The button disappearing is the user's specified completion signal.
    Never click a download button while refresh remains visible.
    """
    refresh = page.get_by_role('button', name='ステータス更新', exact=True)
    deadline = time.monotonic() + wait_seconds
    clicks = 0
    # The screen should initially display the refresh control.
    try:
        refresh.wait_for(state='visible', timeout=min(wait_seconds * 1000, 30000))
    except PlaywrightTimeoutError as exc:
        raise CCUSError('REFRESH_BUTTON_NOT_FOUND', 'ステータス更新ボタンが最初から表示されません', 'report_wait') from exc

    while True:
        if refresh.count() == 0 or not refresh.is_visible():
            print(f'ステータス更新ボタンの消失を確認しました（クリック回数: {clicks}）', flush=True)
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CCUSError('REPORT_NOT_READY', 'ステータス更新ボタンが制限時間内に消えません',
                            'report_wait', {'clicks': clicks, 'wait_seconds': wait_seconds})
        try:
            refresh.click(timeout=min(10000, max(1000, int(remaining * 1000))))
            clicks += 1
            print(f'ステータス更新をクリックしました（{clicks}回）', flush=True)
        except PlaywrightTimeoutError as exc:
            if refresh.count() == 0 or not refresh.is_visible():
                return
            raise CCUSError('REFRESH_CLICK_TIMEOUT', 'ステータス更新ボタンをクリックできません',
                            'report_wait', {'clicks': clicks}) from exc
        # Give the site time to update before the next click.
        page.wait_for_timeout(min(3000, max(1, int((deadline - time.monotonic()) * 1000))))

def download_calendar(page, site_id, month, wait_seconds, download_index, output_dir, stage):
    stage['value'] = 'site_navigation'
    print('現場一覧へ移動します', flush=True)
    click_menu(page, '510_閲覧')
    click_menu(page, '60_自社に関する現場・就業履歴')
    stage['value'] = 'site_search'
    page.locator('input[name="siteId"]').fill(site_id)
    page.get_by_role('button', name='\uf002 検索', exact=True).click()
    wait_for_site(page, site_id, wait_seconds)

    stage['value'] = 'calendar_export'
    page.get_by_role('button', name='就業履歴（月別カレンダー）').click()
    try:
        page.get_by_role('combobox').nth(1).select_option(month, timeout=15000)
    except PlaywrightError as exc:
        raise CCUSError('MONTH_NOT_AVAILABLE', f'対象年月 {month} を選択できません', stage['value']) from exc
    page.get_by_role('button', name='CSV出力').click()
    page.get_by_role('button', name='はい', exact=True).click()
    page.get_by_role('button', name='はい', exact=True).click()

    stage['value'] = 'report_navigation'
    click_menu(page, '910_ダウンロード')
    click_menu(page, '10_帳票ダウンロード')

    stage['value'] = 'report_wait'
    wait_until_refresh_disappears(page, wait_seconds)

    stage['value'] = 'file_download'
    buttons = page.get_by_role('button', name='ダウンロード', exact=True)
    if buttons.count() <= download_index:
        raise CCUSError('DOWNLOAD_BUTTON_NOT_FOUND', 'ダウンロードボタンが見つかりません', stage['value'])
    if buttons.count() > 1:
        print('注意: ダウンロード対象が複数あります。選択した行が今回の帳票か確認してください。', flush=True)
    with page.expect_download(timeout=60000) as info:
        buttons.nth(download_index).click()
    download = info.value
    failure = download.failure()
    if failure:
        raise CCUSError('DOWNLOAD_FAILED', 'ファイルのダウンロードに失敗しました', stage['value'], {'reason': failure})
    output_dir.mkdir(parents=True, exist_ok=True)
    original_name = Path(download.suggested_filename.replace('\\', '/')).name
    if not original_name or original_name in ('.', '..'):
        raise CCUSError('INVALID_FILENAME', 'ダウンロードファイル名が不正です', stage['value'])
    path = output_dir / original_name
    if path.exists():
        raise CCUSError('FILE_ALREADY_EXISTS', '同名ファイルが存在します。上書きしません', stage['value'], {'file_path': str(path)})
    download.save_as(str(path))
    print('ダウンロード完了:', path, flush=True)
    return path

def main():
    parser = argparse.ArgumentParser(description='CCUS月別カレンダー取得')
    parser.add_argument('--site-id', required=True)
    parser.add_argument('--month', required=True)
    parser.add_argument('--wait-seconds', type=int, default=180)
    parser.add_argument('--download-index', type=int, default=0)
    parser.add_argument('--output-dir', default=str(BASE_DIR / 'downloads'))
    parser.add_argument('--headless', action='store_true')
    args = parser.parse_args()
    stage = {'value': 'validation'}
    page = None
    try:
        if not re.fullmatch(r'[0-9]+', args.site_id):
            raise CCUSError('INVALID_SITE_ID', '現場IDは数字のみで指定してください', stage['value'])
        if not re.fullmatch(r'[0-9]{6}', args.month) or not 1 <= int(args.month[4:]) <= 12:
            raise CCUSError('INVALID_MONTH', '年月はYYYYMM形式で指定してください', stage['value'])
        if args.wait_seconds < 1 or args.download_index < 0:
            raise CCUSError('INVALID_ARGUMENT', '待機時間は1以上、ダウンロード番号は0以上で指定してください', stage['value'])
        output_dir = Path(args.output_dir).expanduser().resolve()
        if output_dir.exists() and not output_dir.is_dir():
            raise CCUSError('INVALID_OUTPUT_DIR', '保存先はフォルダを指定してください', stage['value'])
        load_dotenv(BASE_DIR / '.env')
        url, login_id, password = (os.getenv(k) for k in ('LOGIN_URL', 'LOGIN_ID', 'LOGIN_PASSWORD'))
        if not all((url, login_id, password)):
            raise CCUSError('CONFIG_MISSING', '.envのCCUS認証設定が不足しています', 'configuration')
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=args.headless, slow_mo=200)
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            try:
                stage['value'] = 'login'
                page.goto(url, wait_until='domcontentloaded', timeout=60000)
                page.locator('input[name="loginId"]').fill(login_id)
                page.locator('input[name="password"]').fill(password)
                page.get_by_role('button', name='ログイン').click()
                page.locator('a').filter(has_text='510_閲覧').wait_for(state='visible', timeout=60000)
                print('ログイン完了', flush=True)
                path = download_calendar(page, args.site_id, args.month, args.wait_seconds,
                                         args.download_index, output_dir, stage)
                result(True, None, 'ダウンロード完了', 'completed', file_path=str(path),
                       site_id=args.site_id, month=args.month)
                return 0
            finally:
                if sys.exc_info()[0] is not None:
                    SCREENSHOT_DIR.mkdir(exist_ok=True)
                    try:
                        screenshot = SCREENSHOT_DIR / f'calendar_error_{datetime.now():%Y%m%d_%H%M%S}.png'
                        page.screenshot(path=str(screenshot), full_page=True, timeout=10000)
                        print('エラー画面:', screenshot, flush=True)
                    except Exception:
                        pass
                context.close()
                browser.close()
    except CCUSError as exc:
        result(False, exc.code, str(exc), exc.stage, details=exc.details)
        return 2
    except PlaywrightTimeoutError as exc:
        result(False, 'PLAYWRIGHT_TIMEOUT', '画面操作がタイムアウトしました', stage['value'], details={'error': str(exc)[:400]})
        return 3
    except PlaywrightError as exc:
        result(False, 'PLAYWRIGHT_ERROR', 'ブラウザ操作に失敗しました', stage['value'], details={'error': str(exc)[:400]})
        return 4
    except Exception as exc:
        result(False, 'UNEXPECTED_ERROR', str(exc), stage['value'])
        return 5

if __name__ == '__main__':
    sys.exit(main())
