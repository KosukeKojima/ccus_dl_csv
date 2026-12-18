import os
import requests
from dotenv import load_dotenv

# .envを読み込む
load_dotenv()

ACCESS_TOKEN = os.getenv("BOX_ACCESS_TOKEN")
FOLDER_ID = os.getenv("BOX_FOLDER_ID")

if not ACCESS_TOKEN or not FOLDER_ID:
    raise RuntimeError("Boxの認証情報が設定されていません")

headers = {
    "Authorization": f"Bearer {ACCESS_TOKEN}"
}

# ① 認証ユーザーの確認
user_response = requests.get(
    "https://api.box.com/2.0/users/me",
    headers=headers,
    timeout=30
)

print("=== Box認証ユーザー ===")
print("HTTP Status:", user_response.status_code)

if user_response.ok:
    user = user_response.json()
    print("User ID:", user.get("id"))
    print("User Name:", user.get("name"))
else:
    print(user_response.text)

# ② フォルダ情報の取得
folder_response = requests.get(
    f"https://api.box.com/2.0/folders/{FOLDER_ID}",
    headers=headers,
    params={
        "fields": "id,name,permissions,owned_by"
    },
    timeout=30
)

print("\n=== Boxフォルダ情報 ===")
print("HTTP Status:", folder_response.status_code)

if folder_response.ok:
    folder = folder_response.json()

    print("Folder ID:", folder.get("id"))
    print("Folder Name:", folder.get("name"))
    print("Permissions:", folder.get("permissions"))
    print("Owner:", folder.get("owned_by"))

else:
    error = folder_response.json()
    print("Error Code:", error.get("code"))
    print("Message:", error.get("message"))