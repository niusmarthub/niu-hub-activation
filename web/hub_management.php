<?php
declare(strict_types=1);

session_start();
header('Content-Type: text/html; charset=utf-8');
header('Cache-Control: no-store');
header('X-Content-Type-Options: nosniff');
if (!isset($_SESSION['user_id'])) {
    header('Location: index.php');
    exit;
}

require '/home/o1h7cnyp7fbo/niusmart_private/config.php';
$pdo = new PDO(
    'mysql:host=' . DB_HOST . ';dbname=' . DB_NAME . ';charset=utf8mb4',
    DB_USER,
    DB_PASS,
    [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC]
);
require_once __DIR__ . '/access.php';
if (niuRole($pdo) !== 'root') {
    http_response_code(403);
    exit('Accès réservé au compte root.');
}

function hubManagementText(string $value): string
{
    return htmlspecialchars($value, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function unitIdentifier(string $name): ?string
{
    $value = $_POST[$name] ?? null;
    if (!is_string($value) || !preg_match('/\A[^\p{C}]{0,100}\z/u', $value)) {
        throw new InvalidArgumentException('Chaque numéro doit contenir au maximum 100 caractères.');
    }
    $value = trim($value);
    return $value === '' ? null : $value;
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$token = $_SESSION['niu_hub_management_csrf'] ??= bin2hex(random_bytes(32));
$saved = $_SESSION['niu_hub_management_saved'] ?? false;
unset($_SESSION['niu_hub_management_saved']);
$error = '';
if ($method === 'POST') {
    $submittedToken = $_POST['csrf'] ?? null;
    if (!is_string($submittedToken) || !hash_equals($token, $submittedToken)) {
        http_response_code(403);
        exit('La session du formulaire a expiré. Rechargez la page.');
    }
    $site = filter_var($_POST['site_id'] ?? null, FILTER_VALIDATE_INT, ['options' => ['min_range' => 1]]);
    try {
        if ($site === false) {
            throw new InvalidArgumentException('Unité invalide.');
        }
        $serial = unitIdentifier('unit_serial');
        $intertek = unitIdentifier('intertek_number');
        $pdo->beginTransaction();
        $siteQuery = $pdo->prepare('SELECT id FROM sites WHERE id = ? AND active = 1 FOR UPDATE');
        $siteQuery->execute([$site]);
        if ($siteQuery->fetchColumn() === false) {
            throw new InvalidArgumentException('Unité active introuvable.');
        }
        $write = $pdo->prepare('
            INSERT INTO niu_site_identifiers (site_id, unit_serial, intertek_number)
            VALUES (?, ?, ?)
            ON DUPLICATE KEY UPDATE unit_serial = ?, intertek_number = ?
        ');
        $write->execute([$site, $serial, $intertek, $serial, $intertek]);
        $pdo->commit();
        $_SESSION['niu_hub_management_saved'] = true;
        header('Location: hub_management.php#unit-' . $site, true, 303);
        exit;
    } catch (InvalidArgumentException $exception) {
        if ($pdo->inTransaction()) {
            $pdo->rollBack();
        }
        http_response_code(422);
        $error = $exception->getMessage();
    } catch (PDOException $exception) {
        if ($pdo->inTransaction()) {
            $pdo->rollBack();
        }
        http_response_code(503);
        $error = 'Enregistrement temporairement indisponible.';
    }
} elseif ($method !== 'GET') {
    header('Allow: GET, POST');
    http_response_code(405);
    exit;
}

try {
    $units = $pdo->query('
        SELECT s.id, s.name, i.unit_serial, i.intertek_number
        FROM sites s
        LEFT JOIN niu_site_identifiers i ON i.site_id = s.id
        WHERE s.active = 1
        ORDER BY s.name, s.id
    ')->fetchAll();
    $inventory = $pdo->query('
        SELECT h.site_id, h.hub_serial, h.addon_version, h.reported_at
        FROM niu_hub_inventory h
        JOIN sites s ON s.id = h.site_id AND s.active = 1
        ORDER BY h.reported_at DESC
    ')->fetchAll();
    $latestHub = [];
    foreach ($inventory as $hub) {
        $latestHub[(int)$hub['site_id']] ??= $hub;
    }
} catch (PDOException $exception) {
    http_response_code(503);
    exit('Liste des unités temporairement indisponible.');
}
?>
<!doctype html>
<html lang="fr">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Gestion des hubs | NiuSmart</title>
</head>
<body>
<main>
    <h1>Gestion des hubs</h1>
    <h2>Identification des unités</h2>
    <?php if ($saved): ?><p role="status">Numéros enregistrés.</p><?php endif; ?>
    <?php if ($error !== ''): ?><p role="alert"><?= hubManagementText($error) ?></p><?php endif; ?>
    <?php if ($units === []): ?><p>Aucune unité active.</p><?php endif; ?>
    <?php foreach ($units as $unit): ?>
        <?php $id = (int)$unit['id']; $hub = $latestHub[$id] ?? []; ?>
        <form method="post" id="unit-<?= $id ?>">
            <fieldset>
                <legend><?= hubManagementText((string)$unit['name']) ?></legend>
                <dl>
                    <dt>N° de série du hub</dt>
                    <dd><?= hubManagementText($hub['hub_serial'] ?? 'En attente du hub') ?></dd>
                    <dt>Version installée</dt>
                    <dd><?= hubManagementText($hub['addon_version'] ?? 'En attente du hub') ?></dd>
                    <?php if (isset($hub['reported_at'])): ?>
                        <dt>Dernier relevé (UTC)</dt>
                        <dd><?= hubManagementText($hub['reported_at']) ?></dd>
                    <?php endif; ?>
                </dl>
                <input type="hidden" name="site_id" value="<?= $id ?>">
                <input type="hidden" name="csrf" value="<?= hubManagementText($token) ?>">
                <label>N° de série de l’unité
                    <input name="unit_serial" maxlength="100"
                        value="<?= hubManagementText((string)$unit['unit_serial']) ?>">
                </label>
                <label>N° Intertek
                    <input name="intertek_number" maxlength="100"
                        value="<?= hubManagementText((string)$unit['intertek_number']) ?>">
                </label>
                <button type="submit">Enregistrer</button>
            </fieldset>
        </form>
    <?php endforeach; ?>
</main>
</body>
</html>
