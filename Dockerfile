FROM php:8.4.29-apache-trixie

## https://hub.docker.com/_/php/tags?page=1&name=apache
## Pinned to a patch release so every build provably contains the PHP security fixes
## (8.4.27: CVE-2026-109618, CVE-2026-109619; 8.4.28: session, date, phar and DOM fixes;
## 8.4.29: CVE-2026-151113 mod_php use-after-free, CVE-2026-151070, CVE-2026-150728). Bump deliberately.

ARG DEBIAN_FRONTEND=noninteractive





# Install Webserver dep
# apt-get upgrade pulls Debian security fixes (e.g. apache2) that are newer than the base image build
RUN apt-get update -qq && \
    apt-get -yq upgrade && \
    apt-get -yq --no-install-recommends install \
    msmtp-mta \
    ca-certificates \
    git \
    vim \
    ssh \
    wget \
    libpng-dev \
    libzip-dev \
    zip \
    ghostscript \
    libmagickwand-dev \
    libyaml-dev \
    # cron req
    busybox-static \
    # mysql client for upgrade backup/restore (mysqldump + mysql)
    default-mysql-client \
    # yaml support for user prov
    && pecl install yaml-2.3.0 \
    # INSTALL IMAGICK
    #&& pecl install imagick \
    #&& docker-php-ext-enable imagick \
    # INSTALL MYSQLI AND OTHER DOCKER FUN
    && docker-php-ext-install gd zip mysqli \
    ### cleanup
    && rm -r /var/lib/apt/lists/*

#  Install imagick from source at a pinned release tag (3.8.0+ supports PHP 8.4)
ARG IMAGICK_VERSION=3.8.1
RUN apt-get update -qq && \
    apt-get -yq --no-install-recommends install git && \
    git clone https://github.com/Imagick/imagick.git --depth 1 --branch ${IMAGICK_VERSION} /tmp/imagick && \
    cd /tmp/imagick && \
    phpize && \
    ./configure && \
    make && \
    make install && \
    docker-php-ext-enable imagick && \
    # cleanup
    apt-get -yq purge git && \
    rm -r /tmp/imagick /var/lib/apt/lists/*


# ImageMagick policy. Debian's ImageMagick 7 policy (trixie) only blocks URL/HTTP(S), so PostScript
# and PDF would be readable and writable. Keep the bookworm behaviour: the Ghostscript-backed
# formats stay blocked, PDF may only be read (REDCap renders PDF previews).
RUN f=/etc/ImageMagick-7/policy.xml && test -f "$f" && \
    sed -i 's#</policymap>#  <policy domain="coder" rights="none" pattern="{PS,PS2,PS3,EPS,EPI,EPSF,EPSI,XPS}" />\n  <policy domain="coder" rights="read" pattern="PDF" />\n</policymap>#' "$f" && \
    grep -q 'rights="read" pattern="PDF"' "$f"

# REDCap Container configs,templates and scripts
COPY container_assets /opt/redcap-docker/assets

RUN chmod -R +x /opt/redcap-docker/assets/scripts/

# Deploy php.ini
RUN mv /opt/redcap-docker/assets/config/php/php.ini /usr/local/etc/php/php.ini && \
    chmod 644 /usr/local/etc/php/php.ini
# Deploy other php ini files
RUN mv /opt/redcap-docker/assets/config/php/conf.d/*  /usr/local/etc/php/conf.d/ && \
    chmod 644 /usr/local/etc/php/conf.d/* && \
    rm -r /opt/redcap-docker/assets/config/php
# Deploy apache virtual host
RUN rm -R /etc/apache2/sites-enabled && \
    mv /opt/redcap-docker/assets/config/apache2/sites-enabled /etc/apache2/sites-enabled && \
    chmod -R 644 /etc/apache2/sites-enabled
# Deploy apache config
RUN mv /opt/redcap-docker/assets/config/apache2/conf-enabled/* /etc/apache2/conf-enabled && \
    chmod -R 644 /etc/apache2/conf-enabled && \
    rm -r /opt/redcap-docker/assets/config/apache2


# Desired REDCap version — when set the container auto-installs or auto-upgrades to this version.
# Set REDCAP_AUTO_UPGRADE=true to also enable automatic upgrades on boot (default: false).
ENV REDCAP_VERSION=
ENV REDCAP_AUTO_UPGRADE=false
# Disable REDCap's browser-based Easy Upgrade by keeping the webroot read-only for www-data.
# Easy Upgrade requires the web process to write PHP files to the webroot, which is a security
# risk on production servers. Set to true only if you specifically need the in-browser upgrade
# tool — the container's own redcap-upgrade command does NOT require this to be enabled.
ENV REDCAP_EASY_UPGRADE_ENABLE=false
# Let admins install external modules in REDCap's Control Center (Repo download, module delete).
# Makes only <webroot>/modules writable for www-data; the rest of the webroot stays read-only.
# www-data can then write PHP that Apache executes, so enable it only where admins need it.
# Module provisioning (MODULE_PROV.md) works without it.
ENV REDCAP_MODULES_WEB_INSTALL_ENABLE=false
# Run a file-integrity check against a canonical REDCap download on every boot.
# Disabled by default because it requires a download and slows startup.
# Aborts boot if tampering is detected.
ENV REDCAP_INTEGRITY_CHECK_ON_BOOT=false
# Request guard (PHP auto_prepend_file) that runs before REDCap on every web request.
# Virtual patch for CVE-2026-90817 (survey passthrough RCE) — see SECURITY.md.
# Keep it on; upgrading REDCap is still the real fix.
ENV REDCAP_REQUEST_GUARD=true
# HTTP security headers (see SECURITY.md). An empty value means the image does not set
# that header. HTTP_SECURITY_HEADERS_MODE: override (image value replaces REDCap's or a
# module's own) or fallback (image value only when REDCap or a module sends none).
ENV HTTP_HEADER_X_FRAME_OPTIONS="SAMEORIGIN"
ENV HTTP_HEADER_REFERRER_POLICY="strict-origin-when-cross-origin"
ENV HTTP_HEADER_PERMISSIONS_POLICY="geolocation=(), camera=(), microphone=(), payment=()"
ENV HTTP_SECURITY_HEADERS_MODE="override"
# Default header config for the image; regenerated from the env vars on every start
RUN bash -c '. /opt/redcap-docker/assets/scripts/startup-scripts/80_security_headers.sh' && \
    apache2ctl -t

ENV REDCAP_DOCKER_SCRIPTS_DEBUG=false
ENV WWW_DATA_UID=33
ENV WWW_DATA_GID=33
ENV AT_BOOT_RUN_SQL_SCRIPTS_FROM_LOCATION=/opt/redcap-docker/sql_scripts_run_once
RUN mkdir -p $AT_BOOT_RUN_SQL_SCRIPTS_FROM_LOCATION
ENV FIX_REDCAP_DIR_PERMISSIONS=true
ENV PHP_INI_SCAN_DIR=:/config/php/custom_inis
ENV SERVER_NAME=localhost
ENV SERVER_ADMIN=root
ENV SERVER_ALIAS=localhost
ENV APACHE_RUN_HOME=/var/www
ENV APACHE_DOCUMENT_ROOT=/var/www/html
ENV APACHE_ERROR_LOG=/dev/stdout
ENV APACHE_ACCESS_LOG=/dev/stdout
ENV REDCAP_INSTALL_ENABLE=true
ENV REDCAP_INSTALL_SQL_SCRIPT_PATH=/config/redcap/install/install.sql
ENV REDCAP_SUSPEND_SITE_ADMIN=false

# REDCap community portal credentials used by the in-place upgrader
ENV REDCAP_COMMUNITY_USER=
ENV REDCAP_COMMUNITY_PASSWORD=

# Directory where the upgrader stores pre-upgrade database backups
ENV REDCAP_UPGRADE_BACKUP_DIR=/opt/redcap-docker/backups
RUN mkdir -p $REDCAP_UPGRADE_BACKUP_DIR

# USER Provisioning
ENV ENABLE_USER_PROV=true
ENV USER_PROV_FILE_DIR=/opt/redcap-docker/users
RUN mkdir -p $USER_PROV_FILE_DIR
ENV USER_PROV_OVERWRITE_EXISTING=false
# External Module Provisioning (see MODULE_PROV.md)
ENV ENABLE_MODULE_PROV=false
ENV MODULE_PROV_DEFAULT_ENABLE=false
ENV MODULE_PROV_FILE_DIR=/opt/redcap-docker/modules
RUN mkdir -p $MODULE_PROV_FILE_DIR
# Project provisioning from REDCap project XML files (see PROJECT_PROV.md)
ENV ENABLE_PROJECT_PROV=false
ENV PROJECT_PROV_FILE_DIR=/opt/redcap-docker/projects
ENV PROJECT_PROV_DOWNLOAD_TIMEOUT=600
RUN mkdir -p $PROJECT_PROV_FILE_DIR
# Application default config
ENV RCCONF_redcap_base_url=http://localhost
ENV RCCONF_password_algo=sha512
ENV RCCONF_hook_functions_file=/var/www/html/hook_functions.php
# cron default config
ENV CRON_MODE=false
ENV CRON_INTERVAL="*/5 * * * *"
ENV CRON_RUN_JOB_ON_START=false
ENV CRON_HEALTH_STATE_FILE=/tmp/cron-health.txt
# periodic data export via the REDCap API, runs in the cron container (see DATA_EXPORT.md)
ENV ENABLE_DATA_EXPORT=false
ENV EXPORT_API_URL=
ENV EXPORT_API_TIMEOUT=3600
ENV EXPORT_API_VERIFY_TLS=true
ENV EXPORT_DIR=/opt/redcap-docker/exports
ENV EXPORT_JOBS_FILE_DIR=/opt/redcap-docker/export-jobs
ENV EXPORT_DEFAULT_KEEP=0
ENV EXPORT_SERVICE_USERNAME=redcap_docker_export
ENV EXPORT_STATE_DIR=/tmp/redcap-export-state
RUN mkdir -p $EXPORT_DIR $EXPORT_JOBS_FILE_DIR
RUN ln -s /opt/redcap-docker/assets/scripts/redcap_export.sh /usr/bin/redcap-export
# register cron command
RUN ln -s /opt/redcap-docker/assets/scripts/cron-job.sh /usr/bin/redcap-cron
# register in-place upgrade and install commands
RUN ln -s /opt/redcap-docker/assets/scripts/redcap_upgrade.sh /usr/bin/redcap-upgrade
RUN ln -s /opt/redcap-docker/assets/scripts/redcap_install.sh /usr/bin/redcap-install
# register file integrity checker
RUN ln -s /opt/redcap-docker/assets/scripts/redcap_integrity_check.sh /usr/bin/redcap-integrity-check
# Enable apache extensions
RUN a2enmod proxy_http
RUN a2enmod rewrite
RUN a2enmod headers

# log mstmp (sendmail) to stdout
ENV MSMTP_logfile=-

# define healthcheck
HEALTHCHECK --interval=5s --timeout=3s CMD /opt/redcap-docker/assets/scripts/healthcheck.sh

CMD ["/opt/redcap-docker/assets/scripts/container_start.sh"]
