<?php
declare(strict_types=1);

require_once __DIR__ . '/hub_reset_common.php';
header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function resetReply(int $status, string $state, array $extra = []): never
{
    http_response_code($status);
    echo json_encode(['success' => $status === 200, 'status' => $state] + $extra);
    exit;
}

if (($_SERVER['REQUEST_METHOD'] ?? '') !== 'POST') {
    header('Allow: POST');
    resetReply(405, 'method');
}
$raw = file_get_contents('php://input', false, null, 0, 4097);
$body = is_string($raw) && strlen($raw) <= 4096 ? json_decode($raw, true) : null;
$action = $body['action'] ?? null;
$site = $body['site_id'] ?? null;
$identity = $body['hub_identifier'] ?? null;
if (!in_array($action, ['status', 'authorize', 'complete'], true) || !is_int($site) || $site < 1
    || !is_string($identity) || !preg_match('/\Aniu-[a-f0-9]{32}\z/', $identity)) {
    resetReply(400, 'invalid');
}
require '/home/o1h7cnyp7fbo/niusmart_private/config.php';

try {
    $pdo = new PDO(
        'mysql:host=' . DB_HOST . ';dbname=' . DB_NAME . ';charset=utf8mb4',
        DB_USER, DB_PASS,
        [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]
    );
    $pdo->beginTransaction();
    $lock = $pdo->prepare('SELECT id FROM sites WHERE id = ? FOR UPDATE');
    $lock->execute([$site]);
    if (!$lock->fetchColumn()) {
        resetReply(403, 'unauthorized');
    }
    if ($action === 'complete') {
        $receipt = $body['receipt'] ?? null;
        $requestId = $body['request_id'] ?? null;
        if (!is_int($requestId) || $requestId < 1 || !is_string($receipt) || !preg_match('/\A[a-f0-9]{64}\z/', $receipt)) {
            resetReply(400, 'invalid');
        }
        $find = $pdo->prepare('SELECT * FROM niu_hub_resets WHERE id = ? AND site_id = ? AND hub_identifier = ? FOR UPDATE');
        $find->execute([$requestId, $site, $identity]);
        $reset = $find->fetch();
        if (!$reset || !in_array($reset['state'], ['authorized', 'completed'], true)
            || !hash_equals((string)$reset['receipt_hash'], hash('sha256', $receipt))) {
            resetReply(403, 'unauthorized');
        }
        if ($reset['state'] !== 'completed') {
            $update = $pdo->prepare("UPDATE hub_activations SET status = 'expired' WHERE id = ? AND site_id = ? AND hub_identifier = ? AND status = 'redeemed'");
            $update->execute([$reset['activation_id'], $site, $identity]);
            if ($update->rowCount() !== 1) {
                resetReply(409, 'activation_changed');
            }
            $pdo->prepare('DELETE FROM hub_api_keys_pending WHERE site_id = ?')->execute([$site]);
            $pdo->prepare('UPDATE device_connections SET api_key = ? WHERE site_id = ? AND active = 1 ORDER BY id DESC LIMIT 1')
                ->execute([bin2hex(random_bytes(32)), $site]);
            $pdo->prepare('DELETE FROM niu_hub_inventory WHERE site_id = ? AND hub_identifier = ?')
                ->execute([$site, $identity]);
            $pdo->prepare("UPDATE niu_hub_resets SET state = 'completed', completed_at = UTC_TIMESTAMP() WHERE id = ?")
                ->execute([$requestId]);
        }
        $pdo->commit();
        resetReply(200, 'completed');
    }

    $key = $body['api_key'] ?? null;
    $binding = $pdo->prepare("
        SELECT dc.api_key, dc.device_code FROM device_connections dc
        JOIN sites s ON s.id = dc.site_id AND s.active = 1
        WHERE dc.site_id = ? AND dc.active = 1
          AND EXISTS (SELECT 1 FROM hub_activations a
                      WHERE a.site_id = dc.site_id AND a.hub_identifier = ? AND a.status = 'redeemed')
        ORDER BY dc.id DESC LIMIT 1 FOR UPDATE
    ");
    $binding->execute([$site, $identity]);
    $hub = $binding->fetch();
    if (!$hub || !is_string($key) || !hash_equals((string)$hub['api_key'], $key)) {
        resetReply(403, 'unauthorized');
    }
    $find = $pdo->prepare("
        SELECT * FROM niu_hub_resets WHERE site_id = ? AND hub_identifier = ?
          AND state IN ('pending','authorized') AND expires_at > UTC_TIMESTAMP() AND attempts < 5
        ORDER BY id DESC LIMIT 1 FOR UPDATE
    ");
    $find->execute([$site, $identity]);
    $reset = $find->fetch();
    if ($action === 'status') {
        $pdo->commit();
        resetReply(200, $reset ? 'awaiting_code' : 'none');
    }
    $code = $body['code'] ?? null;
    $ip = $body['netbird_ip'] ?? null;
    if (!$reset || !is_string($code) || !preg_match('/\A[A-F0-9]{4}(?:-[A-F0-9]{4}){3}\z/', $code)
        || !is_string($ip) || !filter_var($ip, FILTER_VALIDATE_IP, FILTER_FLAG_IPV4)) {
        resetReply(403, 'code_refused');
    }
    if (!hash_equals($reset['code_hash'], hash('sha256', $code))) {
        $pdo->prepare("UPDATE niu_hub_resets SET attempts = attempts + 1 WHERE id = ? AND state = 'pending'")
            ->execute([$reset['id']]);
        $pdo->commit();
        resetReply(403, 'code_refused');
    }
    $receipt = hash('sha256', 'niu-reset:' . $reset['id'] . ':' . $identity . ':' . $code);
    if ($reset['state'] !== 'authorized') {
        hubResetRenamePeer($ip, $hub['device_code'], $reset['temporary_name']);
        $pdo->prepare("UPDATE niu_hub_resets SET state = 'authorized', receipt_hash = ? WHERE id = ?")
            ->execute([hash('sha256', $receipt), $reset['id']]);
    }
    $pdo->commit();
    resetReply(200, 'authorized', ['request_id' => (int)$reset['id'], 'receipt' => $receipt,
        'temporary_name' => $reset['temporary_name']]);
} catch (Throwable $exception) {
    if (isset($pdo) && $pdo->inTransaction()) {
        $pdo->rollBack();
    }
    resetReply(503, 'unavailable');
}
