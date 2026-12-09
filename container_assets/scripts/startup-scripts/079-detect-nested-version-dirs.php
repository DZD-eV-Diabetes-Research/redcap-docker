<?php

// Boot-time warning for REDCap version directories one level too deep, e.g.
// <webroot>/redcap/redcap_v17.3.34 next to a working <webroot>/redcap_v16.0.49.
//
// REDCap's zip archives contain a top-level redcap/ folder. Unpacked into the
// mounted webroot during a manual update, the new version directory lands there:
// the startup scripts ignore it, /redcap_vX.Y.Z/upgrade.php answers 404, and
// Apache serves the stray copy under /redcap/ (#31).
//
// Never blocks startup and never moves files: the installed version keeps
// working, and the webroot is the operator's mount. The case without any
// top-level version directory stops earlier, in container_start.sh.

if (PHP_SAPI !== 'cli') {
    exit(1);
}

require_once __DIR__ . '/php_helpers/redcap_info.php';

$doc_root = rtrim(get_redcap_source_path() ?: '/var/www/html', '/');
$nested   = find_nested_redcap_version_dirs($doc_root);
if (!$nested) {
    exit(0);
}

$installed = get_highest_redcap_version_no($doc_root);
$desired   = trim(getenv('REDCAP_VERSION') ?: '');
$host_root = './data/redcap';
$log       = fn(string $line = '') => printf("[NESTED-DIRS] %s\n", $line);

// Newer than what is installed: the operator most likely wanted to add it.
// Same or older: a stray copy that nothing uses.
$newer = [];
$stray = [];
foreach ($nested as $rel) {
    $version = substr(basename($rel), strlen('redcap_v'));
    if ($installed === null || version_compare($version, $installed, '>')) {
        $newer[$rel] = $version;
    } else {
        $stray[$rel] = $version;
    }
}

echo "\n";
$log("WARNING: REDCap version directories one level too deep in $doc_root:");
foreach ($nested as $rel) {
    $log("    $doc_root/$rel");
}
$log("REDCap's zip archives contain a top-level 'redcap/' folder. When the archive is");
$log("unpacked into the mounted directory, the version directory lands one level too deep.");
$log(sprintf("The container only uses version directories directly in %s%s.",
    $doc_root, $installed !== null ? " (newest there: redcap_v$installed)" : ''));
$log("The misplaced copies are still reachable over the web, their PHP files included.");

foreach ($newer as $rel => $version) {
    if ($desired !== '' && $desired === $version) {
        $log("REDCAP_VERSION=$desired matches $rel, but the reconciler does not look there:");
        $log("it will download v$version again (or skip the upgrade) instead of using these files.");
    }
}

$log("Fix on the host, in the directory mounted to $doc_root (shown here as $host_root):");
foreach ($newer as $rel => $version) {
    $log("  $rel is newer than the installed version, move it up:");
    $log("    mv '$host_root/$rel' '$host_root/'");
}
foreach ($stray as $rel => $version) {
    $log("  $rel is the installed version or older and not used, delete it:");
    $log("    rm -rf '$host_root/$rel'");
}
$parents = array_unique(array_map('dirname', $nested));
$log("Then delete the folder it was unpacked into once nothing else in it is needed:");
foreach ($parents as $parent) {
    $log("    ls -A '$host_root/$parent'    # check, then: rm -r '$host_root/$parent'");
}
$log("Restart the container afterwards. See REDCAP_UPGRADE.md, method 3.");
echo "\n";

exit(0);
