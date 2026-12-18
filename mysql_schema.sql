-- Execute once in the selected MySQL database.
-- Existing site master tables are not modified.
CREATE TABLE IF NOT EXISTS ccus_box_upload_history (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  request_id VARCHAR(32) NOT NULL,
  site_id VARCHAR(32) NOT NULL,
  target_month CHAR(6) NOT NULL,
  file_type ENUM('monthly','calendar') NOT NULL,
  box_folder_id VARCHAR(64) NOT NULL,
  box_file_id VARCHAR(64) NOT NULL,
  file_name VARCHAR(255) NOT NULL,
  action ENUM('CREATED','UPDATED','SKIPPED') NOT NULL,
  processed_at_utc DATETIME(6) NOT NULL,
  INDEX idx_site_month (site_id, target_month),
  INDEX idx_box_file (box_file_id),
  INDEX idx_request (request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
