#!/bin/bash
# ON NEW INSTALL: make the directories REDCap writes to owned by the web user.
# Only edocs (file repository) and temp/. The rest of the webroot is left alone:
# with FIX_REDCAP_DIR_PERMISSIONS=true, 90-fix_permissions.sh sets it read-only,
# with false the operator manages it, and the web process must not get write
# access to REDCap's PHP files behind their back.
if [[ -z "${RCCONF_edoc_path}" ]]; then
    # RCCONF_edoc_path is not set
    REDCAP_FILE_REPOSITORY_PATH="${APACHE_DOCUMENT_ROOT}/edocs"
else
    REDCAP_FILE_REPOSITORY_PATH=${RCCONF_edoc_path}
fi
permissionFile="${REDCAP_FILE_REPOSITORY_PATH}/.delete_to_recheck_permissions.txt"
if [[ ! -f "${permissionFile}" ]]; then
    echo "Verifying permissions on file repository ${REDCAP_FILE_REPOSITORY_PATH} and ${APACHE_DOCUMENT_ROOT}/temp"
    mkdir -p "${REDCAP_FILE_REPOSITORY_PATH}" "${APACHE_DOCUMENT_ROOT}/temp"
    chown -R -h "$WWW_DATA_UID:$WWW_DATA_GID" "${REDCAP_FILE_REPOSITORY_PATH}" "${APACHE_DOCUMENT_ROOT}/temp"
    echo "Delete this file and recreate the web container to verify the file permissions of this directory" >"$permissionFile"
else
    echo "To force permission verification, delete ${permissionFile} and re-run."
fi
