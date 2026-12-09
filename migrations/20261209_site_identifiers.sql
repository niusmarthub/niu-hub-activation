CREATE TABLE IF NOT EXISTS niu_site_identifiers (
  site_id BIGINT UNSIGNED NOT NULL,
  unit_serial VARCHAR(100) DEFAULT NULL,
  intertek_number VARCHAR(100) DEFAULT NULL,
  PRIMARY KEY (site_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS niu_hub_inventory (
  hub_serial CHAR(14) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  hub_identifier CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  site_id BIGINT UNSIGNED NOT NULL,
  addon_version VARCHAR(32) NOT NULL,
  reported_at DATETIME NOT NULL,
  PRIMARY KEY (hub_serial),
  UNIQUE KEY uq_niu_hub_identifier (hub_identifier),
  KEY idx_niu_hub_inventory_site (site_id, reported_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
