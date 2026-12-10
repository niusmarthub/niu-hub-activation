CREATE TABLE IF NOT EXISTS niu_hub_resets (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  site_id BIGINT UNSIGNED NOT NULL,
  activation_id BIGINT UNSIGNED NOT NULL,
  hub_identifier CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  code_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  receipt_hash CHAR(64) CHARACTER SET ascii COLLATE ascii_bin DEFAULT NULL,
  temporary_name VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  expires_at DATETIME NOT NULL,
  attempts TINYINT UNSIGNED NOT NULL DEFAULT 0,
  state ENUM('pending', 'authorized', 'completed', 'cancelled') NOT NULL DEFAULT 'pending',
  completed_at DATETIME DEFAULT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uq_niu_hub_reset_name (temporary_name),
  KEY idx_niu_hub_reset_site (site_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
