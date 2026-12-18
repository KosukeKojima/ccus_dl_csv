"""Box: create, skip same-JST-day, or upload a new file version.
Temporary policy: compare Box modified_at (not CSV embedded export timestamp).
"""
import json
from datetime import datetime, timezone, timedelta
from pathlib import Path
import httpx

JST = timezone(timedelta(hours=9))

class BoxUploadError(Exception):
    def __init__(self, code, message, status=502):
        super().__init__(message)
        self.code = code
        self.status = status


def check_response(response):
    if response.status_code in (200, 201):
        return
    errors = {401: ('BOX_UNAUTHORIZED', 'Boxトークンが無効または期限切れです'),
              403: ('BOX_FORBIDDEN', 'Boxへのアクセス権限がありません'),
              404: ('BOX_FOLDER_NOT_FOUND', 'Boxの対象ファイルまたはフォルダが見つかりません'),
              409: ('BOX_CONFLICT', 'Box上で同名ファイルの競合が発生しました')}
    code, msg = errors.get(response.status_code, ('BOX_API_ERROR', 'Box APIの処理に失敗しました'))
    raise BoxUploadError(code, f'{msg} (HTTP {response.status_code})', 409 if response.status_code == 409 else 502)


async def find_file(client, folder_id, name):
    marker = None
    while True:
        params = {'limit': 1000, 'usemarker': 'true', 'fields': 'id,type,name,modified_at'}
        if marker:
            params['marker'] = marker
        r = await client.get(f'https://api.box.com/2.0/folders/{folder_id}/items', params=params)
        check_response(r)
        data = r.json()
        matches = [x for x in data.get('entries', []) if x.get('type') == 'file' and x.get('name') == name]
        if len(matches) > 1:
            raise BoxUploadError('BOX_AMBIGUOUS_FILE', 'Box内に同名ファイルが複数あります', 409)
        if matches:
            return matches[0]
        marker = data.get('next_marker')
        if not marker:
            return None


async def upload_to_box(file_path: Path, folder_id: str, access_token: str, *, now=None) -> dict:
    file_path = Path(file_path)
    if not file_path.is_file():
        raise BoxUploadError('LOCAL_FILE_NOT_FOUND', 'アップロード元ファイルが存在しません', 500)
    if not folder_id.isdigit():
        raise BoxUploadError('INVALID_BOX_FOLDER', 'BoxフォルダIDが不正です', 422)
    today = (now or datetime.now(JST)).astimezone(JST).date()
    headers = {'Authorization': f'Bearer {access_token}'}
    try:
        async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(180.0, connect=20.0)) as client:
            existing = await find_file(client, folder_id, file_path.name)
            if existing:
                modified = existing.get('modified_at')
                if not modified:
                    raise BoxUploadError('BOX_DATE_MISSING', 'Boxの更新日時を取得できません')
                try:
                    box_date = datetime.fromisoformat(modified.replace('Z', '+00:00')).astimezone(JST).date()
                except ValueError as exc:
                    raise BoxUploadError('BOX_DATE_INVALID', 'Boxの更新日時を解析できません') from exc
                if box_date >= today:
                    return {'action': 'SKIPPED', 'id': existing['id'], 'name': file_path.name,
                            'folder_id': folder_id, 'box_modified_date': box_date.isoformat()}
                url = f"https://upload.box.com/api/2.0/files/{existing['id']}/content"
                attributes = {'name': file_path.name}
                action = 'UPDATED'
            else:
                url = 'https://upload.box.com/api/2.0/files/content'
                attributes = {'name': file_path.name, 'parent': {'id': folder_id}}
                action = 'CREATED'
            with file_path.open('rb') as stream:
                response = await client.post(url, data={'attributes': json.dumps(attributes)},
                                             files={'file': (file_path.name, stream, 'application/octet-stream')})
            check_response(response)
            try:
                entry = response.json()['entries'][0]
                return {'action': action, 'id': entry['id'], 'name': entry['name'], 'folder_id': folder_id}
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                raise BoxUploadError('BOX_INVALID_RESPONSE', 'Box APIの応答が不正です') from exc
    except httpx.HTTPError as exc:
        raise BoxUploadError('BOX_CONNECTION_ERROR', 'Box APIへの接続に失敗しました') from exc
