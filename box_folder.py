"""Find or create the YYYYMM child folder under a specified Box parent."""
import httpx
from box_upload import BoxUploadError, check_response


async def ensure_month_folder(parent_folder_id: str, month: str, token: str) -> dict:
    if not parent_folder_id.isdigit() or len(month) != 6 or not month.isdigit() or not 1 <= int(month[4:]) <= 12:
        raise BoxUploadError('INVALID_FOLDER_ARGUMENT', '親フォルダIDまたは年月が不正です', 422)
    headers = {'Authorization': f'Bearer {token}'}
    try:
        async with httpx.AsyncClient(headers=headers, timeout=httpx.Timeout(40, connect=15)) as client:
            marker = None
            while True:
                params = {'limit': 1000, 'usemarker': 'true', 'fields': 'id,type,name'}
                if marker:
                    params['marker'] = marker
                r = await client.get(f'https://api.box.com/2.0/folders/{parent_folder_id}/items', params=params)
                check_response(r)
                data = r.json()
                for entry in data.get('entries', []):
                    if entry.get('name') == month:
                        if entry.get('type') != 'folder':
                            raise BoxUploadError('BOX_NAME_CONFLICT', '同名のファイルが存在し、年月フォルダを作成できません', 409)
                        return {'id': entry['id'], 'name': month, 'action': 'EXISTING', 'parent_id': parent_folder_id}
                marker = data.get('next_marker')
                if not marker:
                    break
            response = await client.post('https://api.box.com/2.0/folders', json={
                'name': month, 'parent': {'id': parent_folder_id}
            })
            if response.status_code == 409:
                # Another request may have created the folder. Resolve the conflict's folder ID.
                try:
                    conflicts = response.json().get('context_info', {}).get('conflicts')
                    if isinstance(conflicts, list):
                        conflicts = next((x for x in conflicts if x.get('type') == 'folder' and x.get('name') == month), None)
                    if isinstance(conflicts, dict) and conflicts.get('type') == 'folder' and conflicts.get('name') == month:
                        return {'id': conflicts['id'], 'name': month, 'action': 'EXISTING', 'parent_id': parent_folder_id}
                except (ValueError, KeyError, TypeError):
                    pass
            check_response(response)
            folder = response.json()
            return {'id': folder['id'], 'name': month, 'action': 'CREATED', 'parent_id': parent_folder_id}
    except httpx.HTTPError as exc:
        raise BoxUploadError('BOX_CONNECTION_ERROR', 'Boxフォルダ操作中に通信エラーが発生しました') from exc
