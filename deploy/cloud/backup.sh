#!/usr/bin/env bash
# Taking and reading backups, shared by backup-tenant, upgrade-tenant, restore-tenant and
# delete-tenant. Sourced after lib.sh and load_cloud.

# take_backup NAME LABEL: prints the archive's path. LABEL "final" marks the one kept after a
# customer is deleted (never pruned). A suspended customer's database is started for the dump.
take_backup() {
  local name="$1" label="${2:+$2-}" work dir file asleep=""
  work="$(mktemp -d)"
  dir="$(backup_dir "$name")"
  mkdir -p "$dir"
  chmod 700 "$dir"
  if [ "$(tenant "$name" TENANT_STATUS)" = suspended ]; then
    asleep=yes
    t_start_database "$name" >&2
  fi
  if ! t_dump "$name" "$work/db.dump" || ! t_dump_ok "$work/db.dump" "$name"; then
    rm -rf "$work"
    [ -z "$asleep" ] || t_suspend "$name" >&2
    warn "Could not dump the database of $name"
    return 1
  fi
  [ -z "$asleep" ] || t_suspend "$name" >&2
  cp "$(tenant_env "$name")" "$(tenant_secrets "$name")" "$work/"
  [ -f "$(tenant_dir "$name")/extra.env" ] && cp "$(tenant_dir "$name")/extra.env" "$work/"
  {
    printf 'name=%s\ntaken=%s\nversion=%s\ntarget=%s\n' "$name" "$(now)" "$(tenant "$name" TENANT_VERSION)" "$TARGET"
    printf 'sha256=%s\n' "$(openssl dgst -sha256 "$work/db.dump" | awk '{print $NF}')"
  } >"$work/manifest"
  file="$dir/${label}$name-$(stamp).tar.gz"
  tar -czf "$file" -C "$work" .
  rm -rf "$work"
  file="$(seal "$file")"
  chmod 600 "$file"
  prune_backups "$name"
  printf '%s' "$file"
}

# open_backup FILE DIR: unpack into DIR and check the dump against its manifest
open_backup() {
  local archive
  [ -r "$1" ] || fail "Cannot read $1"
  archive="$(unseal "$1" "$2")"
  tar -xzf "$archive" -C "$2" || fail "$1 is not a backup made by backup-tenant"
  rm -f "$2/backup.tar.gz"
  [ -f "$2/db.dump" ] && [ -f "$2/manifest" ] && [ -f "$2/tenant.env" ] && [ -f "$2/secrets.env" ] ||
    fail "$1 is not a backup made by backup-tenant"
  [ "$(openssl dgst -sha256 "$2/db.dump" | awk '{print $NF}')" = "$(get_var "$2/manifest" sha256)" ] ||
    fail "$1 is damaged: the database dump does not match its checksum"
}
