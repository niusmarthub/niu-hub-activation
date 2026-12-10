<?php
declare(strict_types=1);

function hubResetNetBirdConfigured(): bool
{
    return defined('NIU_NETBIRD_API_URL') && is_string(NIU_NETBIRD_API_URL)
        && str_starts_with(NIU_NETBIRD_API_URL, 'https://')
        && defined('NIU_NETBIRD_API_TOKEN') && is_string(NIU_NETBIRD_API_TOKEN)
        && NIU_NETBIRD_API_TOKEN !== '';
}

function hubResetRequest(PDO $pdo, int $site): void
{
    if (!hubResetNetBirdConfigured()) {
        throw new InvalidArgumentException('Configurez la gestion NetBird avant de demander une remise à zéro.');
    }
    $activation = $pdo->prepare('SELECT id, status, hub_identifier FROM hub_activations
                                WHERE site_id = ? ORDER BY id DESC LIMIT 1 FOR UPDATE');
    $activation->execute([$site]);
    $current = $activation->fetch();
    if (!$current || $current['status'] !== 'redeemed' || !$current['hub_identifier']) {
        throw new InvalidArgumentException('Aucun hub activé pour cette unité.');
    }
    $pending = $pdo->prepare("SELECT id FROM niu_hub_resets WHERE site_id = ? AND state = 'authorized' LIMIT 1");
    $pending->execute([$site]);
    if ($pending->fetchColumn()) {
        throw new InvalidArgumentException('Une remise à zéro attend déjà sa confirmation finale.');
    }
    $pdo->prepare("UPDATE niu_hub_resets SET state = 'cancelled' WHERE site_id = ? AND state = 'pending'")
        ->execute([$site]);
    $code = implode('-', str_split(strtoupper(bin2hex(random_bytes(8))), 4));
    $insert = $pdo->prepare('
        INSERT INTO niu_hub_resets (site_id, activation_id, hub_identifier, code_hash, temporary_name, expires_at)
        VALUES (?, ?, ?, ?, ?, DATE_ADD(UTC_TIMESTAMP(), INTERVAL 8 HOUR))
    ');
    $insert->execute([$site, $current['id'], $current['hub_identifier'],
        hash('sha256', $code), 'hub-' . bin2hex(random_bytes(6))]);
    if (!mail('root@niusmart.com', 'NiuSmart - Code de remise a zero',
        "Unité NiuSmart #{$site}\nCode valide 8 heures : {$code}\n\n"
        . "Saisissez ce code dans Niu Hub Activation sur le hub de cette unité.\n",
        ['From' => 'root@niusmart.com', 'Content-Type' => 'text/plain; charset=UTF-8'])) {
        throw new InvalidArgumentException('Le serveur de courriel a refusé le message.');
    }
}

function hubResetNetBird(string $path, ?array $update = null): array
{
    if (!hubResetNetBirdConfigured()) {
        throw new RuntimeException('Accès à la gestion NetBird indisponible.');
    }
    $request = curl_init(rtrim(NIU_NETBIRD_API_URL, '/') . $path);
    curl_setopt_array($request, [
        CURLOPT_RETURNTRANSFER => true, CURLOPT_TIMEOUT => 8, CURLOPT_FOLLOWLOCATION => false,
        CURLOPT_HTTPHEADER => ['Authorization: Token ' . NIU_NETBIRD_API_TOKEN,
            'Accept: application/json', 'Content-Type: application/json'],
    ]);
    if ($update !== null) {
        curl_setopt($request, CURLOPT_CUSTOMREQUEST, 'PUT');
        curl_setopt($request, CURLOPT_POSTFIELDS, json_encode($update, JSON_THROW_ON_ERROR));
    }
    $raw = curl_exec($request);
    $code = curl_getinfo($request, CURLINFO_RESPONSE_CODE);
    curl_close($request);
    if (!is_string($raw) || $code !== 200) {
        throw new RuntimeException('La gestion NetBird a refusé le renommage.');
    }
    $result = json_decode($raw, true, 32, JSON_THROW_ON_ERROR);
    if (!is_array($result)) {
        throw new RuntimeException('Réponse NetBird inattendue.');
    }
    return $result;
}

function hubResetRenamePeer(string $ip, string $currentName, string $newName): void
{
    $matches = array_values(array_filter(hubResetNetBird('/peers'), static function ($peer) use ($ip, $currentName, $newName): bool {
        return is_array($peer) && ($peer['ip'] ?? null) === $ip
            && in_array(strtolower((string)($peer['name'] ?? '')), [strtolower($currentName), $newName], true);
    }));
    if (count($matches) !== 1 || !is_string($matches[0]['id'] ?? null)) {
        throw new RuntimeException('Pair NetBird du site introuvable.');
    }
    $peer = $matches[0];
    if ($peer['name'] === $newName) {
        return;
    }
    $settings = ['name' => $newName];
    foreach (['ssh_enabled', 'login_expiration_enabled', 'inactivity_expiration_enabled', 'approval_required'] as $field) {
        if (is_bool($peer[$field] ?? null)) {
            $settings[$field] = $peer[$field];
        } elseif ($field !== 'approval_required') {
            throw new RuntimeException('Réglages NetBird incomplets.');
        }
    }
    // The PUT endpoint accepts assigned group IDs, not group objects.
    if (!is_array($peer['groups'] ?? null)) {
        throw new RuntimeException('Groupes NetBird indisponibles.');
    }
    $settings['groups'] = array_column($peer['groups'], 'id');
    if (count($settings['groups']) !== count($peer['groups'])) {
        throw new RuntimeException('Groupes NetBird incomplets.');
    }
    $result = hubResetNetBird('/peers/' . rawurlencode($peer['id']), $settings);
    if (($result['id'] ?? null) !== $peer['id'] || ($result['ip'] ?? null) !== $ip
        || ($result['name'] ?? null) !== $newName) {
        throw new RuntimeException('Le renommage NetBird reste à confirmer.');
    }
}
