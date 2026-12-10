<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');

function inventoryReply(int $status, string $result): void
{
    http_response_code($status);
    echo json_encode(['success' => $status === 200, 'status' => $result]);
    exit;
}

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    header('Allow: POST');
    inventoryReply(405, 'method');
}

$raw = file_get_contents('php://input', false, null, 0, 4097);
$data = is_string($raw) && strlen($raw) <= 4096 ? json_decode($raw, true) : null;
$site = $data['site_id'] ?? null;
$identity = $data['hub_identifier'] ?? null;
$serial = $data['hub_serial'] ?? null;
$version = $data['addon_version'] ?? null;
$key = $data['api_key'] ?? null;
if (!is_int($site) || $site < 1
    || !is_string($identity) || !preg_match('/\Aniu-[a-f0-9]{32}\z/', $identity)
    || !is_string($serial) || !preg_match('/\ANIUHUB[A-Z]{8}\z/', $serial)
    || !is_string($version) || strlen($version) > 32
    || !preg_match('/\A(?:[0-9]+\.[0-9]+\.[0-9]+|[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]{2})\z/', $version)
    || !is_string($key) || $key === '') {
    inventoryReply(400, 'invalid_payload');
}

require '/home/o1h7cnyp7fbo/niusmart_private/config.php';

try {
    $pdo = new PDO(
        'mysql:host=' . DB_HOST . ';dbname=' . DB_NAME . ';charset=utf8mb4',
        DB_USER,
        DB_PASS,
        [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]
    );
    $pdo->beginTransaction();
    $query = $pdo->prepare("
        SELECT dc.api_key
        FROM device_connections dc
        JOIN sites s ON s.id = dc.site_id AND s.active = 1
        WHERE dc.site_id = ? AND dc.active = 1
            AND EXISTS (
                SELECT 1 FROM hub_activations a
                WHERE a.site_id = dc.site_id AND a.hub_identifier = ? AND a.status = 'redeemed'
            )
        ORDER BY dc.id DESC LIMIT 1 FOR UPDATE
    ");
    $query->execute([$site, $identity]);
    $authorizedKey = $query->fetchColumn();
    if (!is_string($authorizedKey) || !hash_equals($authorizedKey, $key)) {
        $pdo->rollBack();
        inventoryReply(403, 'unauthorized');
    }

    $read = $pdo->prepare('
        SELECT hub_serial, hub_identifier FROM niu_hub_inventory
        WHERE hub_serial = ? OR hub_identifier = ? FOR UPDATE
    ');
    $read->execute([$serial, $identity]);
    $matches = $read->fetchAll();
    if ($matches === []) {
        $write = $pdo->prepare('
            INSERT INTO niu_hub_inventory (hub_serial, hub_identifier, site_id, addon_version, reported_at)
            VALUES (?, ?, ?, ?, UTC_TIMESTAMP())
        ');
        $write->execute([$serial, $identity, $site, $version]);
    } elseif (count($matches) === 1 && $matches[0]['hub_serial'] === $serial
        && $matches[0]['hub_identifier'] === $identity) {
        $write = $pdo->prepare('
            UPDATE niu_hub_inventory SET site_id = ?, addon_version = ?, reported_at = UTC_TIMESTAMP()
            WHERE hub_serial = ?
        ');
        $write->execute([$site, $version, $serial]);
    } else {
        $pdo->rollBack();
        inventoryReply(409, 'identity_conflict');
    }
    $pdo->commit();
    inventoryReply(200, 'recorded');
} catch (PDOException $exception) {
    if (isset($pdo) && $pdo->inTransaction()) {
        $pdo->rollBack();
    }
    inventoryReply(503, 'unavailable');
}
