"""Persist Box upload outcomes to a dedicated MySQL audit table."""
import os
from datetime import datetime, timezone
import pymysql

class MySQLHistoryError(Exception):
    pass


def record_box_result(*, request_id, site_id, month, file_type, box_result):
    """One committed row per Box operation. Never store credentials."""
    required = ('MYSQL_HOST', 'MYSQL_USER', 'MYSQL_PASSWORD', 'MYSQL_DATABASE')
    missing = [k for k in required if os.getenv(k) is None]
    if missing:
        raise MySQLHistoryError('MySQL設定不足: ' + ', '.join(missing))
    action = box_result['action']
    if action not in ('CREATED', 'UPDATED', 'SKIPPED'):
        raise MySQLHistoryError('不正なBox処理結果')
    sql = '''INSERT INTO ccus_box_upload_history
      (request_id, site_id, target_month, file_type, box_folder_id,
       box_file_id, file_name, action, processed_at_utc)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)'''
    try:
        connection = pymysql.connect(
            host=os.environ['MYSQL_HOST'],
            port=int(os.getenv('MYSQL_PORT', '3306')),
            user=os.environ['MYSQL_USER'],
            password=os.environ['MYSQL_PASSWORD'],
            database=os.environ['MYSQL_DATABASE'],
            charset='utf8mb4', connect_timeout=10, read_timeout=15, write_timeout=15,
            autocommit=False,
        )
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, (request_id, site_id, month, file_type,
                                     box_result['folder_id'], box_result['id'],
                                     box_result['name'], action,
                                     datetime.now(timezone.utc).replace(tzinfo=None)))
                history_id = cursor.lastrowid
            connection.commit()
            return history_id
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
    except (pymysql.MySQLError, ValueError, KeyError) as exc:
        raise MySQLHistoryError('MySQLへの処理履歴登録に失敗しました') from exc
