#!/usr/bin/env bash

# PASS VARIABLES TO APACHE?
. /etc/apache2/envvars
. /opt/redcap-docker/assets/scripts/debug_echo.sh
# Check if we should run in cron mode, if yes only start cron service

debug_echo "PHP_INI_SCAN_DIR: $PHP_INI_SCAN_DIR"
debug_echo "'php --ini': $(php --ini)"
# Chmod PHP INI scan directories to 755 (readable + traversable)
IFS=':' read -ra dirs <<< "$PHP_INI_SCAN_DIR"; for dir in "${dirs[@]}"; do [[ -d "$dir" ]] && chmod 755 "$dir" 2>/dev/null; done
if [[ "${CRON_MODE}" =~ ^(1|[yY]|[yY]es|[tT]rue)$ ]]; then
    . /opt/redcap-docker/assets/scripts/get_php_ini_dirs.sh
    echo "Setup REDCap Cron Service..."
    # Load Docker secrets (*_FILE) so the cron job inherits DB credentials etc.
    # In web mode these are sourced via the startup-scripts/*.sh glob below; cron
    # mode does not run that glob, so source the loader explicitly here — before
    # the printenv snapshot that is handed to busybox crond.
    . /opt/redcap-docker/assets/scripts/startup-scripts/05_load_secrets.sh
    #  Export the PHP env to be able to feed it to busybox, with the current php ini files added.
    #  `export -p` quotes the values, so JSON (e.g. EXPORT_JOBS) and passwords with quotes or '$' survive
    ENV_EXPORT_FILE="/etc/container-environment.sh"
    # The file holds every secret (DB password, salt, community password). The cron jobs run as
    # www-data and only need to read it; root may source it too (docker exec ... redcap-cron),
    # so www-data must not be able to change it.
    (umask 077; export PHP_INI_SCAN_DIR="$(get_php_ini_dirs)"; export -p > "$ENV_EXPORT_FILE")
    chown root:www-data "$ENV_EXPORT_FILE"
    chmod 0640 "$ENV_EXPORT_FILE"
    # config msmtp
    /opt/redcap-docker/assets/scripts/startup-scripts/60_generate_msmtp_config.sh
    # Apply TZ to PHP's date.timezone like in web mode, otherwise cron.php computes
    # alerts and survey invitations in UTC while the web UI uses TZ (#18)
    . /opt/redcap-docker/assets/scripts/startup-scripts/70-update_php_timezone.sh
    # config cronjob
    echo "Define Cronjob"
    /opt/redcap-docker/assets/scripts/startup-scripts/50_define-cronjob.sh
    echo "0" >$CRON_HEALTH_STATE_FILE
    
    
    # if CRON_RUN_JOB_ON_START is set to true we run the cronjob now once before we go into interval mode
    if [[ "${CRON_RUN_JOB_ON_START}" =~ ^(1|[yY]|[yY]es|[tT]rue)$ ]]; then 
        echo "Run inital cron job because env var 'CRON_RUN_JOB_ON_START' set to '$CRON_RUN_JOB_ON_START'..."
        /opt/redcap-docker/assets/scripts/cron-job.sh; 
    else
        echo "Skip cron job run on container start because env var 'CRON_RUN_JOB_ON_START' set to '$CRON_RUN_JOB_ON_START'."
    fi
    chown www-data:www-data $CRON_HEALTH_STATE_FILE
    echo "Start cron service..."
    # start cron service
    exec busybox crond -l 2 -f
else
    echo "Try starting REDCap Docker Webserver..."

    # ── Security advisory warnings ────────────────────────────────────────────
    if [[ "${REDCAP_EASY_UPGRADE_ENABLE}" =~ ^(1|[yY]|[yY]es|[tT]rue)$ ]]; then
        echo ""
        echo "  [SECURITY] REDCAP_EASY_UPGRADE_ENABLE=true: the web process has write access"
        echo "  [SECURITY] to the REDCap webroot. Not recommended for production — see SECURITY.md."
        echo ""
    fi

    if [[ -n "${REDCAP_COMMUNITY_PASSWORD}" ]] && [[ -z "${REDCAP_COMMUNITY_PASSWORD_FILE}" ]]; then
        echo "  [SECURITY] REDCAP_COMMUNITY_PASSWORD is set as a plain environment variable."
        echo "  [SECURITY] Consider using REDCAP_COMMUNITY_PASSWORD_FILE (Docker Secrets) instead."
        echo "  [SECURITY] See SECURITY.md for details."
    fi

    if [[ "${SERVER_NAME}" == "localhost" ]] || [[ "${SERVER_NAME}" == "127.0.0.1" ]]; then
        echo "  [SECURITY] SERVER_NAME=${SERVER_NAME} — TLS is not configured. Use a reverse proxy"
        echo "  [SECURITY] with HTTPS for any network-exposed deployment."
    fi

    if [[ "${RCCONF_redcap_base_url}" == http://* ]] && [[ "${SERVER_NAME}" != "localhost" ]] && [[ "${SERVER_NAME}" != "127.0.0.1" ]]; then
        echo "  [SECURITY] RCCONF_redcap_base_url uses http:// — data will be transmitted unencrypted."
        echo "  [SECURITY] Configure TLS via a reverse proxy and set the URL to https://..."
    fi
    # ─────────────────────────────────────────────────────────────────────────

    # DEPLOY CUSTOM DATABASE CONFIG (before startup scripts so the reconciler can connect)
    mkdir -p ${APACHE_DOCUMENT_ROOT}
    cp /opt/redcap-docker/assets/config/redcap/database.php ${APACHE_DOCUMENT_ROOT}/database.php

    # CHECK IF REDCAP FILES ARE EXISTENT #

    # Initialize the variable to false
    redcap_source_existent=false

    # Check for a version directory (redcap_vX.Y.Z) in the document root. Same
    # rule as get_existent_redcap_version_dirs() in php_helpers/redcap_info.php:
    # strict X.Y.Z name, symlinked directories count.
    version_dir_regex='.*/redcap_v[0-9]+\.[0-9]+\.[0-9]+'
    if find -L "${APACHE_DOCUMENT_ROOT}" -mindepth 1 -maxdepth 1 -type d \
        -regextype posix-extended -regex "$version_dir_regex" | grep -q .; then
        redcap_source_existent=true
    fi

    # REDCap's zip archives contain a top-level redcap/ folder. Unpacked into the
    # mounted directory, the version directory ends up one level too deep
    # (<webroot>/redcap/redcap_vX.Y.Z) and the check above finds nothing (#31).
    # Stop with a precise message instead of "no files found", and instead of
    # downloading REDCap again on top when REDCAP_VERSION is set. Hidden folders
    # are skipped, like find_nested_redcap_version_dirs() does.
    if [ "$redcap_source_existent" = false ]; then
        nested_version_dirs=$(find -L "${APACHE_DOCUMENT_ROOT}" -mindepth 2 -maxdepth 2 -type d \
            -regextype posix-extended -regex "$version_dir_regex" \
            ! -path "${APACHE_DOCUMENT_ROOT}/.*" 2>/dev/null | sort)
        if [ -n "$nested_version_dirs" ]; then
            nested_parents=$(while IFS= read -r dir; do basename "$(dirname "$dir")"; done \
                <<< "$nested_version_dirs" | sort -u)
            echo "Error: No REDCap version directory (redcap_vX.Y.Z) found directly in ${APACHE_DOCUMENT_ROOT},"
            echo "but one level deeper:"
            while IFS= read -r dir; do echo "    $dir"; done <<< "$nested_version_dirs"
            echo "REDCap's zip archives contain a top-level 'redcap/' folder. When the archive is"
            echo "unpacked into the mounted directory, REDCap lands one level too deep."
            echo "Fix on the host: move the contents of that folder up into the directory mounted"
            echo "to ${APACHE_DOCUMENT_ROOT}. For example, with the volume ./data/redcap:${APACHE_DOCUMENT_ROOT}:"
            while IFS= read -r parent; do
                echo "    mv './data/redcap/${parent}/'* ./data/redcap/ && rmdir './data/redcap/${parent}'"
            done <<< "$nested_parents"
            if [ "$(wc -l <<< "$nested_parents")" -gt 1 ]; then
                echo "Several folders contain REDCap: move up only the one you want to use."
            fi
            echo "If mv reports 'Directory not empty', a folder of that name already exists in"
            echo "./data/redcap: merge it by hand, then remove the empty folder."
            exit 1
        fi
    fi

    # If no files and REDCAP_VERSION is set, the boot reconciler (080-redcap-version-reconciler.php)
    # will download and extract the files during the PHP startup script phase below.
    if [ "$redcap_source_existent" = false ] && [ -z "${REDCAP_VERSION}" ]; then
        echo "Error: No REDCap files found in ${APACHE_DOCUMENT_ROOT}."
        echo "Either mount your REDCap source to ${APACHE_DOCUMENT_ROOT}, or set"
        echo "REDCAP_VERSION + REDCAP_COMMUNITY_USER + REDCAP_COMMUNITY_PASSWORD"
        echo "to have the container download REDCap automatically."
        exit 1
    fi

    # DEFAULT TO THE DOCKER DEFAULT CONFIG DIRECTORY
    [ -d /etc/container-config/apache2 ] && cp -RT /etc/container-config/apache2 /etc/apache2
    [ -d /etc/container-config/php ] && cp -RT /etc/container-config/php /usr/local/etc/php/conf.d

    # RUN STARTUP BASH SCRIPTS
    for cmds in /opt/redcap-docker/assets/scripts/startup-scripts/*.sh; do . ${cmds}; done

    # RUN STARTUP PHP SCRIPTS
    #for cmds in /opt/redcap-docker/assets/scripts/startup-scripts/*.php; do php -f ${cmds}; done

    for cmds in /opt/redcap-docker/assets/scripts/startup-scripts/*.php; do
        echo "Run 'php -f ${cmds}'..."
        php -f ${cmds}
    done

    # OPTIONAL: file integrity check before starting Apache
    if [[ "${REDCAP_INTEGRITY_CHECK_ON_BOOT}" =~ ^(1|[yY]|[yY]es|[tT]rue)$ ]]; then
        echo "Running file integrity check (REDCAP_INTEGRITY_CHECK_ON_BOOT=true)..."
        php -f /opt/redcap-docker/assets/scripts/redcap_integrity_check.php
        integrity_exit=$?
        if [[ $integrity_exit -eq 1 ]]; then
            echo ""
            echo "ERROR: File integrity check detected tampering. Refusing to start."
            echo "       Review the output above, then set REDCAP_INTEGRITY_CHECK_ON_BOOT=false"
            echo "       or resolve the detected differences before restarting."
            exit 1
        elif [[ $integrity_exit -eq 2 ]]; then
            echo "WARNING: Integrity check could not complete (missing credentials or download failed)."
            echo "         Continuing startup. Run 'redcap-integrity-check --help' for manual options."
        fi
    fi

    echo "Start REDCap now..."
    # START APACHE
    mkdir -p /var/log/apache2
    exec /usr/sbin/apache2 -DFOREGROUND
fi
