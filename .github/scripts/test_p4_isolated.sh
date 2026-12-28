#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# No external DSNs. Tests exercise real migrations in a fresh socket-only cluster.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
if (( EUID == 0 )); then
    echo "Run lifecycle tests as an unprivileged user." >&2
    exit 2
fi
if [[ -v A11OY_P4_DATABASE_URL || -v A11OY_P4_TEST_DATABASE_URL || -v P4_PREFLIGHT_DSN || -v P4_PREFLIGHT_FIXTURE_DSN || -v DATABASE_URL ]]; then
    echo "Unset database URLs before starting the disposable lifecycle suite." >&2
    exit 2
fi
# libpq allows environment defaults to redirect a connection even with host set.
for var in ${!PG@}; do
    unset "$var"
done
pgbin=$(pg_config --bindir)
for tool in initdb pg_ctl createdb; do
    test -x "$pgbin/$tool" || { echo "PostgreSQL server binaries required." >&2; exit 2; }
done
work=$(mktemp -d /tmp/a11oy-p4.XXXXXXXXXX)
data=$work/data
cleanup() {
    if [[ -f "$data/postmaster.pid" ]]; then
        "$pgbin/pg_ctl" -D "$data" -m fast -w stop || exit 1
    fi
    # The directory is private and was created by this invocation.
    if [[ $work =~ ^/tmp/a11oy-p4\.[[:alnum:]]{10}$ ]]; then
        rm -rf -- "$work"
    fi
}
trap cleanup EXIT
"$pgbin/initdb" -D "$data" -U p4 --auth-local=trust --auth-host=reject \
    --locale=C --encoding=UTF8 >/dev/null
"$pgbin/pg_ctl" -D "$data" -l "$work/server.log" -w start \
    -o "-c listen_addresses='' -c unix_socket_permissions=0700 -k $work -p 55471"
dsn="postgresql://p4@/postgres?host=$work&port=55471"
export A11OY_P4_TEST_DATABASE_URL=$dsn
"$pgbin/createdb" -h "$work" -U p4 -p 55471 p4_preflight_fixture
export P4_PREFLIGHT_FIXTURE_DSN="postgresql://p4@/p4_preflight_fixture?host=$work&port=55471"
suites=(tests/test_p4_release_lifecycle.py tests/test_p4_upgrade_preflight.py)
if [[ -f routers/p4_outbox_dispatcher.py || -f tests/test_p4_runtime_gaps.py ]]; then
    suites+=(tests/test_p4_runtime_gaps.py)
    if [[ -f tests/test_p4_schema_permissions.py ]]; then
        suites+=(tests/test_p4_schema_permissions.py)
    fi
else
    # The original lifecycle fixture reads the runtime variable at import time.
    export A11OY_P4_DATABASE_URL=$dsn
fi
python -B -m pytest -q -p no:cacheprovider "${suites[@]}"
node --test tests/p4_release_lifecycle_ui.test.js
