<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function provisioningReply(int $status, array $body = []): never
{
    http_response_code($status);
    echo json_encode(['success' => $status === 200] + $body, JSON_THROW_ON_ERROR);
    exit;
}

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    header('Allow: POST');
    provisioningReply(405);
}
$key = $_SERVER['HTTP_X_API_KEY'] ?? '';
$raw = file_get_contents('php://input', false, null, 0, 1025);
$body = is_string($raw) && strlen($raw) <= 1024 ? json_decode($raw, true) : null;
$identity = $body['hub_identifier'] ?? null;
if (!is_string($key) || $key === '' || strlen($key) > 512 || !is_string($identity)
    || !preg_match('/\Aniu-[a-f0-9]{32}\z/', $identity)) {
    provisioningReply(403);
}

$private = '/home/o1h7cnyp7fbo/niusmart_private';
require $private . '/config.php';
try {
    $db = new PDO(
        'mysql:host=' . DB_HOST . ';dbname=' . DB_NAME . ';charset=utf8mb4',
        DB_USER, DB_PASS,
        [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]
    );
    $auth = $db->prepare("
        SELECT dc.site_id, dc.device_code, dc.api_key
        FROM device_connections dc JOIN sites s ON s.id = dc.site_id AND s.active = 1
        WHERE dc.api_key = ? AND dc.active = 1 AND EXISTS (
            SELECT 1 FROM hub_activations a WHERE a.site_id = dc.site_id
              AND a.hub_identifier = ? AND a.status = 'redeemed'
        ) LIMIT 2
    ");
    $auth->execute([$key, $identity]);
    $matches = $auth->fetchAll();
    if (count($matches) !== 1 || !hash_equals((string)$matches[0]['api_key'], $key)) {
        provisioningReply(403);
    }
    $site = (int)$matches[0]['site_id'];
    $device = $matches[0]['device_code'];
    $path = $private . '/hub_provisioning.json';
    $profile = [];
    if (is_file($path)) {
        $json = file_get_contents($path, false, null, 0, 262145);
        if (!is_string($json) || strlen($json) > 262144) {
            provisioningReply(503);
        }
        $settings = json_decode($json, true, 32, JSON_THROW_ON_ERROR);
        if (!is_array($settings)) {
            provisioningReply(503);
        }
        $profile = $settings[(string)$site][$device] ?? [];
        if (!is_array($profile)) {
            provisioningReply(503);
        }
        // Only the MQTT password can be shared across units.
        $defaultPassword = $settings['_defaults']['router_mqtt_password'] ?? null;
        if (!isset($profile['router_mqtt_password']) && $defaultPassword !== null) {
            $profile['router_mqtt_password'] = $defaultPassword;
        }
    }
    provisioningReply(200, [
        'site_id' => $site, 'device_code' => $device, 'hub_identifier' => $identity,
        'settings' => (object)array_intersect_key($profile, array_flip([
            'router_mqtt_password', 'bms_devices', 'solar_bluetooth_address',
        ])),
    ]);
} catch (Throwable $exception) {
    provisioningReply(503);
}
