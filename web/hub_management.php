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
require_once __DIR__ . '/dashboard_site_status.php';
require_once __DIR__ . '/hub_reset_common.php';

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

function hubManagementLastContact(?string $value, string $timezone): string
{
    if ($value === null || !preg_match('/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}/', $value, $match)) {
        return '—';
    }
    $date = DateTimeImmutable::createFromFormat(
        '!Y-m-d H:i:s',
        str_replace('T', ' ', $match[0]),
        new DateTimeZone('UTC')
    );
    return $date ? $date->setTimezone(new DateTimeZone($timezone))->format('d/m/Y H:i:s') : '—';
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$token = $_SESSION['niu_hub_management_csrf'] ??= bin2hex(random_bytes(32));
$saved = $_SESSION['niu_hub_management_saved'] ?? false;
unset($_SESSION['niu_hub_management_saved']);
$resetSent = $_SESSION['niu_hub_reset_sent'] ?? false;
unset($_SESSION['niu_hub_reset_sent']);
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
        $pdo->beginTransaction();
        $siteQuery = $pdo->prepare('SELECT id FROM sites WHERE id = ? AND active = 1 FOR UPDATE');
        $siteQuery->execute([$site]);
        if ($siteQuery->fetchColumn() === false) {
            throw new InvalidArgumentException('Unité active introuvable.');
        }
        if (($_POST['action'] ?? '') === 'request_reset') {
            hubResetRequest($pdo, $site);
            $pdo->commit();
            $_SESSION['niu_hub_reset_sent'] = true;
            header('Location: hub_management.php#unit-' . $site, true, 303);
            exit;
        }
        $serial = unitIdentifier('unit_serial');
        $intertek = unitIdentifier('intertek_number');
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
        SELECT s.*, i.unit_serial AS management_unit_serial, i.intertek_number AS management_intertek_number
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
$resets = [];
try {
    foreach ($pdo->query('SELECT site_id, state, temporary_name, expires_at > UTC_TIMESTAMP() AS valid_code
                          FROM niu_hub_resets ORDER BY id DESC')->fetchAll() as $reset) {
        $resets[(int)$reset['site_id']] ??= $reset;
    }
} catch (PDOException $exception) {
    $resets = null;
}
$statuses = [];
foreach ($units as $unit) {
    try {
        $statuses[(int)$unit['id']] = niuDashboardSiteStatus($pdo, $unit, false);
    } catch (PDOException $exception) {
        // A status read failure is distinct from a hub going offline.
    }
}
?>
<!doctype html>
<html lang="fr">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Gestion des hubs | NiuSmart</title>
    <style>
        :root { color-scheme: light; font: 16px/1.5 system-ui, sans-serif; color: #12233f; background: #f2f6fb; }
        * { box-sizing: border-box; }
        body { margin: 0; }
        .shell { width: min(1160px, calc(100% - 40px)); margin-inline: auto; }
        .topbar { background: #0d203b; color: #fff; padding: 17px 0; }
        .topbar .shell { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
        .brand { font-weight: 750; letter-spacing: .025em; }
        .topbar a { color: #e7efff; text-underline-offset: 4px; }
        main { padding-block: 28px 44px; }
        h1 { margin: 0 0 22px; font-size: clamp(1.65rem, 4vw, 2.25rem); line-height: 1.15; }
        h2 { margin: 0; font-size: 1.15rem; overflow-wrap: anywhere; }
        .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr)); gap: 16px; }
        .card { min-width: 0; background: #fff; border: 1px solid #dce5f2; border-radius: 12px; padding: 18px; }
        .card:target { border-color: #2467aa; }
        .card-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 12px; }
        .badge { display: inline-flex; align-items: center; gap: 6px; border-radius: 999px; padding: 4px 9px; font-size: .79rem; font-weight: 700; background: #e7edf5; color: #36465d; }
        .badge::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
        .badge[data-state="online"] { background: #e3f5eb; color: #136339; }
        .badge[data-state="offline"] { background: #fce9e9; color: #9d272b; }
        .details { margin: 16px 0; padding: 12px; background: #f5f8fc; border-radius: 8px; display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
        .details .contact { grid-column: 1 / -1; }
        dt { font-size: .8rem; color: #475a73; }
        dd { margin: 2px 0 0; font-weight: 650; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
        .fields { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
        label { display: block; font-size: .86rem; font-weight: 650; }
        input { width: 100%; margin-top: 4px; border: 1px solid #aebcd0; border-radius: 6px; padding: 8px 9px; color: inherit; font: inherit; }
        button { margin-top: 14px; border: 0; border-radius: 6px; padding: 8px 13px; background: #164c86; color: white; font: inherit; font-weight: 650; cursor: pointer; }
        :is(a, input, button):focus-visible { outline: 3px solid #2278d2; outline-offset: 3px; }
        .notice { padding: 10px 12px; border-radius: 8px; background: #e3f5eb; color: #136339; }
        .notice[role="alert"] { background: #fce9e9; color: #9d272b; }
        @media (max-width: 420px) {
            .shell { width: calc(100% - 24px); }
            .fields { grid-template-columns: 1fr; }
        }
    </style>
</head>
<body>
<header class="topbar">
    <div class="shell">
        <span class="brand">NiuSmart</span>
        <a href="dashboard.php">← Tableau de bord</a>
    </div>
</header>
<main class="shell">
    <h1>Gestion des hubs</h1>
    <?php if ($saved): ?><p class="notice" role="status">Numéros enregistrés.</p><?php endif; ?>
    <?php if ($resetSent): ?><p class="notice" role="status">Code envoyé à root@niusmart.com. Il est valide 8 heures.</p><?php endif; ?>
    <?php if ($error !== ''): ?><p class="notice" role="alert"><?= hubManagementText($error) ?></p><?php endif; ?>
    <?php if ($units === []): ?><p>Aucune unité active.</p><?php endif; ?>
    <div class="grid">
    <?php foreach ($units as $unit): ?>
        <?php
        $id = (int)$unit['id'];
        $inventoryHub = $latestHub[$id] ?? [];
        $connection = $statuses[$id]['hub'] ?? null;
        $timezone = (string)($unit['timezone'] ?? '');
        if (!in_array($timezone, timezone_identifiers_list(), true)) {
            $timezone = 'America/Toronto';
        }
        $state = !isset($statuses[$id]) ? 'unavailable' : ($connection
            ? (!empty($connection['online']) ? 'online' : 'offline') : 'waiting');
        $stateText = [
            'online' => 'En ligne', 'offline' => 'Hors ligne',
            'waiting' => 'En attente du premier contact', 'unavailable' => 'État indisponible',
        ][$state];
        ?>
        <section class="card" id="unit-<?= $id ?>" data-site="<?= $id ?>" data-timezone="<?= hubManagementText($timezone) ?>">
            <div class="card-head">
                <h2><?= hubManagementText((string)$unit['name']) ?></h2>
                <span class="badge" data-state="<?= $state ?>"><?= $stateText ?></span>
            </div>
            <dl class="details">
                <div><dt>N° de série du hub</dt><dd><?= hubManagementText($inventoryHub['hub_serial'] ?? '—') ?></dd></div>
                <div><dt>Version installée</dt><dd><?= hubManagementText($inventoryHub['addon_version'] ?? '—') ?></dd></div>
                <div class="contact">
                    <dt>Dernière connexion (heure du site)</dt>
                    <dd data-last-contact><?= hubManagementText(hubManagementLastContact($connection['last_seen_at'] ?? null, $timezone)) ?></dd>
                </div>
            </dl>
            <form method="post" aria-label="Identification de <?= hubManagementText((string)$unit['name']) ?>">
                <input type="hidden" name="site_id" value="<?= $id ?>">
                <input type="hidden" name="csrf" value="<?= hubManagementText($token) ?>">
                <div class="fields">
                    <label>N° de série de l’unité
                        <input name="unit_serial" maxlength="100"
                            value="<?= hubManagementText((string)$unit['management_unit_serial']) ?>">
                    </label>
                    <label>N° Intertek
                        <input name="intertek_number" maxlength="100"
                            value="<?= hubManagementText((string)$unit['management_intertek_number']) ?>">
                    </label>
                </div>
                <button type="submit">Enregistrer</button>
            </form>
            <?php $reset = $resets[$id] ?? null; ?>
            <?php if ($reset && $reset['state'] === 'completed' && !$inventoryHub): ?>
                <p>Hub non activé · NetBird <?= hubManagementText($reset['temporary_name']) ?></p>
            <?php elseif ($reset && $reset['state'] === 'authorized'): ?>
                <p>Remise à zéro autorisée. Nettoyage et confirmation du hub en cours.</p>
            <?php elseif ($reset && $reset['state'] === 'pending' && $reset['valid_code']): ?>
                <p>Remise à zéro en attente du code sur le hub.</p>
            <?php endif; ?>
            <?php if ($inventoryHub && $resets !== null && ($reset['state'] ?? '') !== 'authorized'): ?>
                <form method="post" onsubmit="return confirm('Envoyer le code de remise à zéro à root@niusmart.com ?')">
                    <input type="hidden" name="site_id" value="<?= $id ?>">
                    <input type="hidden" name="csrf" value="<?= hubManagementText($token) ?>">
                    <button type="submit" name="action" value="request_reset">Demander une remise à zéro</button>
                </form>
            <?php elseif ($resets === null): ?>
                <p>Remise à zéro indisponible. Vérifie la migration et la connexion à la base de données.</p>
            <?php elseif (!$inventoryHub && (!$reset || $reset['state'] !== 'completed')): ?>
                <p>Le hub doit apparaître dans l’inventaire avant de demander une remise à zéro.</p>
            <?php endif; ?>
        </section>
    <?php endforeach; ?>
    </div>
</main>
<script>
    const cards = document.querySelectorAll('[data-site]');
    const states = {
        online: 'En ligne', offline: 'Hors ligne',
        waiting: 'En attente du premier contact', unavailable: 'État indisponible'
    };

    function updateBadge(card, state) {
        const badge = card.querySelector('[data-state]');
        badge.dataset.state = state;
        badge.textContent = states[state];
    }

    function contactTime(value, timezone) {
        const date = String(value ?? '').match(/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}/)?.[0];
        if (!date) return '—';
        const instant = new Date(date.replace(' ', 'T') + 'Z');
        if (Number.isNaN(instant.getTime())) return '—';
        const formatter = new Intl.DateTimeFormat('fr-CA', {
            timeZone: timezone, day: '2-digit', month: '2-digit', year: 'numeric',
            hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
        });
        const parts = Object.fromEntries(formatter.formatToParts(instant)
            .map(part => [part.type, part.value]));
        return `${parts.day}/${parts.month}/${parts.year} ${parts.hour}:${parts.minute}:${parts.second}`;
    }

    async function refreshHubStatuses() {
        try {
            if (document.hidden) return;
            const response = await fetch('dashboard_site_status_api.php', {cache: 'no-store'});
            if (!response.ok) throw Error('Statut indisponible');
            const data = await response.json();
            if (!data.success || !data.sites) throw Error('Statut indisponible');
            for (const card of cards) {
                const entry = data.sites[card.dataset.site];
                const hub = entry?.hub;
                updateBadge(card, !entry ? 'unavailable' : !hub ? 'waiting' : hub.online ? 'online' : 'offline');
                if (entry) {
                    card.querySelector('[data-last-contact]').textContent = contactTime(hub?.last_seen_at, card.dataset.timezone);
                }
            }
        } catch (_) {
            for (const card of cards) updateBadge(card, 'unavailable');
        } finally {
            setTimeout(refreshHubStatuses, 10000);
        }
    }

    if (cards.length) setTimeout(refreshHubStatuses, 10000);
</script>
</body>
</html>
