<?php
declare(strict_types=1);

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function cloudReply(int $status, array $body): never
{
    http_response_code($status);
    echo json_encode(['success' => $status === 200] + $body, JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    header('Allow: POST');
    cloudReply(405, ['status' => 'method']);
}
$apiKey = $_SERVER['HTTP_X_API_KEY'] ?? '';
if (!is_string($apiKey) || $apiKey === '' || strlen($apiKey) > 512) {
    cloudReply(403, ['status' => 'unauthorized']);
}
require '/home/o1h7cnyp7fbo/niusmart_private/config.php';

try {
    $pdo = new PDO(
        'mysql:host=' . DB_HOST . ';dbname=' . DB_NAME . ';charset=utf8mb4',
        DB_USER, DB_PASS,
        [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]
    );
    $auth = $pdo->prepare('
        SELECT dc.site_id, dc.device_code, dc.api_key
        FROM device_connections dc JOIN sites s ON s.id = dc.site_id AND s.active = 1
        WHERE dc.api_key = ? AND dc.active = 1 LIMIT 2
    ');
    $auth->execute([$apiKey]);
    $matches = $auth->fetchAll();
    if (count($matches) !== 1 || !hash_equals((string)$matches[0]['api_key'], $apiKey)) {
        cloudReply(403, ['status' => 'unauthorized']);
    }
    $reply = ['site_id' => (int)$matches[0]['site_id'], 'device_code' => $matches[0]['device_code']];
    $allowed = $pdo->prepare('SELECT tuya_device_id FROM site_tuya_devices WHERE site_id = ? AND is_present = 1');
    $allowed->execute([$reply['site_id']]);
    $devices = array_fill_keys($allowed->fetchAll(PDO::FETCH_COLUMN), true);
    if ($devices === []) {
        cloudReply(200, $reply + ['states' => (object)[]]);
    }
    $source = '/home/o1h7cnyp7fbo/public_html/depotniusmart/tuya-local-key/source';
    $script = '/home/o1h7cnyp7fbo/niusmart_private/smartlife_read_states.py';
    $command = [$source . '/.venv/bin/python', $script, (string)$reply['site_id']];
    $worker = proc_open($command, [0 => ['file', '/dev/null', 'r'],
        1 => ['pipe', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes, $source);
    if (!is_resource($worker)) {
        cloudReply(503, ['status' => 'unavailable']);
    }
    $raw = stream_get_contents($pipes[1], 262145);
    fclose($pipes[1]);
    $exit = proc_close($worker);
    $states = is_string($raw) && strlen($raw) <= 262144 ? json_decode($raw, true) : null;
    if ($exit !== 0 || !is_array($states)) {
        cloudReply(503, ['status' => 'unavailable']);
    }
    cloudReply(200, $reply + ['states' => (object)array_intersect_key($states, $devices)]);
} catch (Throwable $exception) {
    cloudReply(503, ['status' => 'unavailable']);
}
