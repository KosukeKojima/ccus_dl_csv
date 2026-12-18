"""CCUS monthly summary downloader with structured error reporting.

Example: python monthly_dl.py --site-id 00215345401371 --month 202209
Requires .env: LOGIN_URL, LOGIN_ID, LOGIN_PASSWORD
On success/error, prints one JSON result prefixed with RESULT_JSON= and sets exit code.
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
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError, Error as PlaywrightError

BASE_DIR = Path(__file__).resolve().parent
DOWNLOAD_DIR = BASE_DIR / "downloads"
SCREENSHOT_DIR = BASE_DIR / "screenshots"
LOG_DIR = BASE_DIR / "logs"

class CCUSError(Exception):
    def __init__(self, code, message, stage, details=None):
        super().__init__(message)
        self.code, self.stage, self.details = code, stage, details or {}


def emit_result(success, code, message, stage, **extra):
    payload = {"success": success, "error_code": code if not success else None,
               "message": message, "stage": stage, "timestamp": datetime.now().isoformat(timespec="seconds")}
    payload.update(extra)
    print("RESULT_JSON=" + json.dumps(payload, ensure_ascii=True), flush=True)
    return payload


def click_menu(page, label, stage):
    locator = page.locator("a").filter(has_text=label)
    if locator.count() != 1:
        raise CCUSError("MENU_NOT_FOUND", f"メニュー '{label}' が一意に見つかりません", stage,
                        {"matches": locator.count()})
    locator.click(timeout=30000)


def wait_for_site_checkbox(page, site_id, wait_seconds):
    stage = "site_search"
    # Codegenで取得したラベル。対象が0件のときは上限まで待つ。
    checkboxes = page.get_by_label("", exact=True)
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        visible = [i for i in range(checkboxes.count()) if checkboxes.nth(i).is_visible()]
        if len(visible) == 1:
            checkboxes.nth(visible[0]).check(timeout=10000)
            print("現場選択完了", flush=True)
            return
        if len(visible) > 1:
            raise CCUSError("SITE_AMBIGUOUS", "選択欄が複数あり現場を特定できません", stage,
                            {"site_id": site_id, "visible_checkboxes": len(visible)})
        print("現場検索結果を待機中...", flush=True)
        page.wait_for_timeout(min(5000, max(1, int((deadline - time.monotonic()) * 1000))))
    raise CCUSError("SITE_NOT_FOUND", "現場の選択欄が表示されません。検索条件または現場IDを確認してください", stage,
                    {"site_id": site_id, "wait_seconds": wait_seconds})


def download_monthly(page, site_id, month, wait_seconds, stage_holder, output_dir):
    stage_holder["stage"] = "site_navigation"
    print("現場一覧へ移動します", flush=True)
    click_menu(page, "510_閲覧", stage_holder["stage"])
    click_menu(page, "60_自社に関する現場・就業履歴", stage_holder["stage"])

    stage_holder["stage"] = "site_search"
    page.locator('input[name="siteId"]').fill(site_id)
    # 「住所検索」と区別するため、Codegenの正確なボタン名を使用。
    page.get_by_role("button", name="\uf002 検索", exact=True).click(timeout=30000)
    wait_for_site_checkbox(page, site_id, wait_seconds)

    stage_holder["stage"] = "monthly_export"
    page.get_by_role("button", name="就業履歴（月別集約）").click()
    try:
        page.get_by_role("combobox").nth(1).select_option(month, timeout=15000)
    except PlaywrightError as exc:
        raise CCUSError("MONTH_NOT_AVAILABLE", f"年月 {month} を選択できません", stage_holder["stage"],
                        {"month": month}) from exc
    page.get_by_role("button", name="CSV出力").click()
    stage_holder["stage"] = "file_download"
    try:
        # Codegenの記録どおり、確認画面の「はい」で直接ダウンロード開始。
        with page.expect_download(timeout=60000) as download_info:
            page.get_by_role("button", name="はい", exact=True).click()
        download = download_info.value
    except PlaywrightTimeoutError as exc:
        raise CCUSError("DOWNLOAD_TIMEOUT", "CSVダウンロードが60秒以内に開始されません", stage_holder["stage"]) from exc
    failure = download.failure()
    if failure:
        raise CCUSError("DOWNLOAD_FAILED", "CSVのダウンロードに失敗しました", stage_holder["stage"],
                        {"reason": failure})
    output_dir.mkdir(parents=True, exist_ok=True)
    # CCUSが通知した元のファイル名をそのまま使用する。
    original_name = Path(download.suggested_filename.replace("\\", "/")).name
    if not original_name or original_name in (".", ".."):
        raise CCUSError("INVALID_FILENAME", "ダウンロードファイル名が不正です", stage_holder["stage"])
    output = output_dir / original_name
    if output.exists():
        raise CCUSError("FILE_ALREADY_EXISTS", "同名ファイルが既に存在します。上書きを防ぐため保存を中止しました", stage_holder["stage"],
                        {"file_path": str(output)})
    download.save_as(str(output))
    print("ダウンロード完了:", output, flush=True)
    return output


def main():
    parser = argparse.ArgumentParser(description="CCUS 月別集約取得")
    parser.add_argument("--site-id", required=True)
    parser.add_argument("--month", required=True)
    parser.add_argument("--wait-seconds", type=int, default=180)
    parser.add_argument("--output-dir", default=str(DOWNLOAD_DIR), help="CSV保存先フォルダ（絶対パスまたはカレントフォルダからの相対パス）")
    parser.add_argument("--headless", action="store_true")
    args = parser.parse_args()
    stage = {"stage": "validation"}
    page = None
    try:
        if not re.fullmatch(r"\d+", args.site_id):
            raise CCUSError("INVALID_SITE_ID", "現場IDは数字で指定してください", stage["stage"])
        if not re.fullmatch(r"\d{6}", args.month) or not 1 <= int(args.month[4:]) <= 12:
            raise CCUSError("INVALID_MONTH", "年月はYYYYMM形式で指定してください", stage["stage"])
        if args.wait_seconds < 1:
            raise CCUSError("INVALID_ARGUMENT", "待機時間は1以上にしてください", stage["stage"])
        output_dir = Path(args.output_dir).expanduser().resolve()
        if output_dir.exists() and not output_dir.is_dir():
            raise CCUSError("INVALID_OUTPUT_DIR", "保存先がフォルダではありません", "validation")
        load_dotenv(BASE_DIR / ".env")
        url, login_id, password = (os.getenv(k) for k in ("LOGIN_URL", "LOGIN_ID", "LOGIN_PASSWORD"))
        if not all((url, login_id, password)):
            raise CCUSError("CONFIG_MISSING", ".env にLOGIN_URL、LOGIN_ID、LOGIN_PASSWORDが必要です", "configuration")

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=args.headless, slow_mo=200)
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            try:
                stage["stage"] = "login"
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                page.locator('input[name="loginId"]').fill(login_id)
                page.locator('input[name="password"]').fill(password)
                page.get_by_role("button", name="ログイン").click()
                try:
                    page.locator("a").filter(has_text="510_閲覧").wait_for(state="visible", timeout=60000)
                except PlaywrightTimeoutError as exc:
                    raise CCUSError("LOGIN_NOT_CONFIRMED", "ログイン後のメニューを確認できません。認証情報やサイト状態を確認してください", "login") from exc
                print("ログイン完了", flush=True)
                output = download_monthly(page, args.site_id, args.month, args.wait_seconds, stage, output_dir)
                emit_result(True, None, "ダウンロード完了", "completed", file_path=str(output),
                            site_id=args.site_id, month=args.month)
                return 0
            finally:
                if page is not None and sys.exc_info()[0] is not None:
                    SCREENSHOT_DIR.mkdir(exist_ok=True)
                    screenshot = SCREENSHOT_DIR / f"monthly_error_{datetime.now():%Y%m%d_%H%M%S}.png"
                    try:
                        page.screenshot(path=str(screenshot), full_page=True, timeout=10000)
                        print("エラー画面:", screenshot, flush=True)
                    except Exception:
                        pass
                context.close()
                browser.close()
    except CCUSError as exc:
        emit_result(False, exc.code, str(exc), exc.stage, details=exc.details)
        return 2
    except PlaywrightTimeoutError as exc:
        emit_result(False, "PLAYWRIGHT_TIMEOUT", "画面操作がタイムアウトしました", stage["stage"],
                    details={"exception": str(exc)[:500]})
        return 3
    except PlaywrightError as exc:
        emit_result(False, "PLAYWRIGHT_ERROR", "ブラウザ操作に失敗しました", stage["stage"],
                    details={"exception": str(exc)[:500]})
        return 4
    except Exception as exc:
        emit_result(False, "UNEXPECTED_ERROR", "予期しないエラーが発生しました", stage["stage"],
                    details={"type": type(exc).__name__, "message": str(exc)[:300]})
        return 5


if __name__ == "__main__":
    sys.exit(main())
