"""CCUS -> Box YYYYMM subfolder -> MySQL history, with rotating error log."""
import asyncio
import hmac
import time
import httpx
import json
import logging
import os
import re
import sys
import tempfile
import uuid
from pathlib import Path
from logging.handlers import RotatingFileHandler

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from box_upload import BoxUploadError, upload_to_box
from box_folder import ensure_month_folder
from mysql_history import MySQLHistoryError, record_box_result

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / '.env')
LOG_DIR = BASE_DIR / 'logs'
LOG_DIR.mkdir(exist_ok=True)
logger = logging.getLogger('ccus_api')
logger.setLevel(logging.INFO)
logger.propagate = False
if not logger.handlers:
    handler = RotatingFileHandler(LOG_DIR / 'ccus_api.log', maxBytes=10 * 1024 * 1024,
                                  backupCount=5, encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    logger.addHandler(handler)
app = FastAPI(title='CCUS CSV Download API', version='1.2.0')
job_lock = asyncio.Lock()

class DownloadRequest(BaseModel):
    site_id: str
    month: str
    box_folder_id: str | None = None  # Parent folder; YYYYMM child is automatic.
    wait_seconds: int = Field(default=180, ge=1, le=900)
    headless: bool = False
    monthly_output_dir: str | None = None
    calendar_output_dir: str | None = None

    @field_validator('site_id')
    @classmethod
    def valid_site(cls, v):
        if not re.fullmatch(r'[0-9]+', v):
            raise ValueError('現場IDは数字のみです')
        return v

    @field_validator('month')
    @classmethod
    def valid_month(cls, v):
        if not re.fullmatch(r'[0-9]{6}', v) or not 1 <= int(v[4:]) <= 12:
            raise ValueError('年月はYYYYMM形式で指定してください')
        return v


def fail(status, code, message, **detail):
    raise HTTPException(status_code=status, detail={'error_code': code, 'message': message, **detail})


def parse_result(text):
    for line in reversed(text.splitlines()):
        if line.startswith('RESULT_JSON='):
            try:
                return json.loads(line[len('RESULT_JSON='):])
            except ValueError:
                return None
    return None


async def run_downloader(script, req, output_dir, request_id):
    script_path = BASE_DIR / script
    if not script_path.is_file():
        fail(500, 'SCRIPT_MISSING', 'ダウンロードスクリプトがありません', script=script)
    cmd = [sys.executable, str(script_path), '--site-id', req.site_id,
           '--month', req.month, '--wait-seconds', str(req.wait_seconds), '--output-dir', str(output_dir)]
    if req.headless:
        cmd.append('--headless')
    env = os.environ.copy()
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    logger.info('request=%s script=%s stage=start site_id=%s month=%s', request_id, script, req.site_id, req.month)
    proc = await asyncio.create_subprocess_exec(*cmd, cwd=str(BASE_DIR), env=env,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=req.wait_seconds * 2 + 180)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        fail(504, 'PROCESS_TIMEOUT', 'CCUSダウンロード処理がタイムアウトしました', script=script)
    result = parse_result(out.decode('utf-8', errors='replace'))
    if proc.returncode or not result or not result.get('success'):
        code = result.get('error_code', 'SCRIPT_FAILED') if result else 'SCRIPT_FAILED'
        message = result.get('message', 'ダウンロードに失敗しました') if result else 'ダウンロードに失敗しました'
        logger.error('request=%s script=%s code=%s exit=%s stage=%s',
                     request_id, script, code, proc.returncode, result.get('stage') if result else None)
        fail(502, code, message, script=script)
    reported = result.get('file_path')
    if not reported:
        fail(500, 'OUTPUT_PATH_MISSING', 'ファイルパスが返されません', script=script)
    path = Path(reported).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    path = path.resolve()
    allowed = Path(output_dir).expanduser()
    if not allowed.is_absolute():
        allowed = BASE_DIR / allowed
    allowed = allowed.resolve()
    if not path.is_file():
        logger.error('request=%s script=%s output_not_found=%s', request_id, script, path)
        fail(500, 'OUTPUT_NOT_FOUND', 'ダウンロードファイルが存在しません', script=script)
    if not path.is_relative_to(allowed):
        logger.error('request=%s script=%s path_mismatch=%s expected=%s', request_id, script, path, allowed)
        fail(500, 'OUTPUT_PATH_MISMATCH', 'ファイル保存先が一致しません', script=script)
    return path


@app.middleware('http')
async def error_logging(request: Request, call_next):
    request_id = uuid.uuid4().hex[:12]
    request.state.request_id = request_id
    try:
        response = await call_next(request)
        if response.status_code >= 400:
            logger.warning('request=%s path=%s status=%s', request_id, request.url.path, response.status_code)
        response.headers['X-Request-ID'] = request_id
        return response
    except Exception:
        logger.exception('request=%s unexpected_error', request_id)
        return JSONResponse(status_code=500, content={'detail': {'error_code': 'INTERNAL_ERROR', 'request_id': request_id}})


@app.get('/health')
def health():
    return {'status': 'ok'}


async def get_box_ccg_token():
    """Obtain a fresh Box CCG token. Never log credentials or token contents."""
    client_id = os.getenv('BOX_CLIENT_ID')
    client_secret = os.getenv('BOX_CLIENT_SECRET')
    enterprise_id = os.getenv('BOX_ENTERPRISE_ID')
    if not all((client_id, client_secret, enterprise_id)):
        fail(503, 'BOX_CONFIG_MISSING', 'BOX_CLIENT_ID / BOX_CLIENT_SECRET / BOX_ENTERPRISE_ID が未設定です')
    try:
        async with httpx.AsyncClient(timeout=25) as client:
            response = await client.post('https://api.box.com/oauth2/token', data={
                'grant_type': 'client_credentials',
                'client_id': client_id,
                'client_secret': client_secret,
                'box_subject_type': 'enterprise',
                'box_subject_id': enterprise_id,
            })
        if response.status_code != 200:
            logger.error('stage=box_ccg status=%s', response.status_code)
            fail(503, 'BOX_AUTH_FAILED', f'Box CCG認証に失敗しました (HTTP {response.status_code})')
        payload = response.json()
        token = payload.get('access_token')
        if not token:
            fail(503, 'BOX_AUTH_FAILED', 'Box認証レスポンスにアクセストークンがありません')
        lifetime = int(payload.get('expires_in', 3600))
        return token, time.monotonic() + max(0, lifetime - 120)
    except (httpx.HTTPError, ValueError) as exc:
        logger.error('stage=box_ccg connection_or_response_error type=%s', type(exc).__name__)
        fail(503, 'BOX_AUTH_FAILED', 'Box認証サーバーとの通信に失敗しました')


@app.post('/api/ccus/download')
async def download_both(req: DownloadRequest, request: Request, x_api_key: str | None = Header(default=None)):
    request_id = request.state.request_id
    expected = os.getenv('CCUS_API_KEY')
    if expected and (not x_api_key or not hmac.compare_digest(x_api_key, expected)):
        fail(401, 'UNAUTHORIZED', 'APIキーが不正です')
    parent_id = req.box_folder_id or os.getenv('BOX_FOLDER_ID')
    if not parent_id:
        fail(503, 'BOX_CONFIG_MISSING', 'Box親フォルダIDが未設定です')
    if not parent_id.isdigit():
        fail(422, 'INVALID_BOX_FOLDER', 'Box親フォルダIDが不正です')
    if job_lock.locked():
        fail(409, 'BUSY', '別の処理が実行中です')

    async with job_lock:
        token, token_expiry = await get_box_ccg_token()
        # First ensure the child folder; this does not touch the existing parent files.
        try:
            target = await ensure_month_folder(parent_id, req.month, token)
            logger.info('request=%s stage=box_folder parent=%s target=%s action=%s',
                        request_id, parent_id, target['id'], target['action'])
        except BoxUploadError as exc:
            logger.error('request=%s stage=box_folder code=%s message=%s', request_id, exc.code, str(exc))
            fail(exc.status, exc.code, str(exc))

        with tempfile.TemporaryDirectory(prefix='ccus_', dir=str(BASE_DIR)) as temp_dir:
            monthly_dir = req.monthly_output_dir or str(Path(temp_dir) / 'monthly')
            calendar_dir = req.calendar_output_dir or str(Path(temp_dir) / 'calendar')
            monthly = await run_downloader('monthly_dl.py', req, monthly_dir, request_id)
            calendar = await run_downloader('calender_dl.py', req, calendar_dir, request_id)
            uploaded = {}
            for file_type, file_path in [('monthly', monthly), ('calendar', calendar)]:
                try:
                    if time.monotonic() >= token_expiry:
                        token, token_expiry = await get_box_ccg_token()
                    outcome = await upload_to_box(file_path, target['id'], token)
                    uploaded[file_type] = outcome
                    outcome['mysql_history_id'] = await asyncio.to_thread(
                        record_box_result, request_id=request_id, site_id=req.site_id,
                        month=req.month, file_type=file_type, box_result=outcome)
                    logger.info('request=%s type=%s action=%s box_id=%s mysql_id=%s',
                                request_id, file_type, outcome['action'], outcome['id'], outcome['mysql_history_id'])
                except BoxUploadError as exc:
                    logger.error('request=%s stage=box_upload type=%s code=%s message=%s',
                                 request_id, file_type, exc.code, str(exc))
                    fail(exc.status, exc.code, str(exc), uploaded_before_failure=uploaded)
                except MySQLHistoryError as exc:
                    logger.exception('request=%s stage=mysql_history type=%s', request_id, file_type)
                    fail(503, 'MYSQL_HISTORY_FAILED', str(exc), uploaded_before_failure=uploaded,
                         warning='Boxへの保存は完了している可能性があります。')
            local_files = {'monthly': str(monthly) if req.monthly_output_dir else None,
                           'calendar': str(calendar) if req.calendar_output_dir else None}
    return {'success': True, 'request_id': request_id, 'site_id': req.site_id,
            'month': req.month, 'box_parent_folder_id': parent_id,
            'box_target_folder': target, 'box_files': uploaded, 'local_files': local_files}
