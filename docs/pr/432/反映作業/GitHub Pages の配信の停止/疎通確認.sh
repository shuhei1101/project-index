#!/bin/sh
set -eu

. "$(dirname "$0")/common.sh"

read_with_retry "Pages の設定" observe
echo "Pages の設定（$STATE）: ok"
check_admin
