"""CCUS: log in with existing .env settings, then record browser actions.

Run: python CCUS-record.py
Requires: pip install playwright python-dotenv; python -m playwright install chromium
"""
import os
from pathlib import Path
from datetime import datetime

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

BASE_DIR = Path(__file__).resolve().parent
SCREENSHOT_DIR = BASE_DIR / "screenshots"
SCREENSHOT_DIR.mkdir(exist_ok=True)


def take_error_screenshot(page, name="error"):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = SCREENSHOT_DIR / f"{name}_{timestamp}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
        print(f"スクリーンショットを保存しました: {path}")
    except Exception as exc:
        print(f"スクリーンショットの保存に失敗しました: {exc}")


def main():
    load_dotenv(BASE_DIR / ".env")
    login_url = os.getenv("LOGIN_URL")
    login_id = os.getenv("LOGIN_ID")
    login_password = os.getenv("LOGIN_PASSWORD")

    for key, value in (("LOGIN_URL", login_url), ("LOGIN_ID", login_id),
                       ("LOGIN_PASSWORD", login_password)):
        if not value:
            raise RuntimeError(f".env に {key} が設定されていません。")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False, slow_mo=300)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        try:
            print("CCUSのログインページを開きます")
            page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
            page.locator('input[name="loginId"]').fill(login_id)
            page.locator('input[name="password"]').fill(login_password)
            page.get_by_role("button", name="ログイン").click()

            # Wait for the menu that appears after successful login.
            page.get_by_text("510_閲覧").wait_for(state="visible", timeout=60000)
            print("ログイン成功。ログイン後URL:", page.url)
            print("Inspectorの Record を有効にして操作を記録してください。")
            print("記録したコードはInspectorからコピーして別ファイルに保存してください。")
            print("終了する際はInspectorのResumeを押してください。")

            page.pause()

            input("記録を終えたらEnterキーを押してください（ブラウザを閉じます）: ")
        except PlaywrightTimeoutError as exc:
            print("タイムアウトが発生しました:", exc)
            take_error_screenshot(page, "timeout")
        except Exception as exc:
            print("エラーが発生しました:", exc)
            take_error_screenshot(page, "error")
        finally:
            context.close()
            browser.close()


if __name__ == "__main__":
    main()
