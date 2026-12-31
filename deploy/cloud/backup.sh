#!/usr/bin/env bash
# Taking and reading backups, shared by backup-tenant, upgrade-tenant, restore-tenant and
# delete-tenant. Sourced after lib.sh and load_cloud.
#
# take_backup is always called as  file="$(take_backup ...)" || ...  where bash's "stop at the
# first error" is off. So every step here is checked by hand, and the path is printed only for
# an archive that was opened again and found whole. Callers delete customers on the strength of
# that path.

# take_backup NAME LABEL: prints the archive's path. LABEL "final" marks the one kept after a
# customer is deleted (never pruned). A suspended customer's database is started for the dump.
take_backup() {
  local name="$1" label="${2:+$2-}" work check dir file sealed asleep="" ok=yes
  backups_sealed || return 1
  work="$(scratch)" || { warn "No room for a scratch folder under $CLOUD_HOME"; return 1; }
  dir="$(backup_dir "$name")"
  mkdir -p "$dir" && chmod 700 "$dir" || { warn "Cannot write to $dir"; return 1; }
  if [ "$(tenant "$name" TENANT_STATUS)" = suspended ]; then
    asleep=yes
    (t_start_database "$name") >&2 || { warn "The database of $name did not start"; return 1; }
  fi
  if ! t_dump "$name" "$work/db.dump" || ! [ -s "$work/db.dump" ] || ! t_dump_ok "$work/db.dump" "$name"; then
    warn "Could not dump the database of $name"
    ok=""
  fi
  if [ -n "$asleep" ]; then
    (t_suspend "$name") >&2 || warn "Could not stop $name again after its backup"
  fi
  [ -n "$ok" ] || return 1

  cp "$(tenant_env "$name")" "$(tenant_secrets "$name")" "$work/" || { warn "Could not copy the settings of $name"; return 1; }
  if [ -f "$(tenant_dir "$name")/extra.env" ]; then
    cp "$(tenant_dir "$name")/extra.env" "$work/" || { warn "Could not copy the settings of $name"; return 1; }
  fi
  local sum
  sum="$(openssl dgst -sha256 "$work/db.dump" | awk '{print $NF}')"
  [ "${#sum}" -eq 64 ] || { warn "Could not checksum the dump of $name"; return 1; }
  printf 'name=%s\ntaken=%s\nversion=%s\ntarget=%s\nsha256=%s\n' \
    "$name" "$(now)" "$(tenant "$name" TENANT_VERSION)" "$TARGET" "$sum" >"$work/manifest" ||
    { warn "Could not write the manifest of $name"; return 1; }

  file="$dir/${label}$name-$(stamp).tar.gz"
  if ! tar -czf "$file" -C "$work" .; then
    rm -f "$file"
    warn "Could not write the archive of $name (is the disk full?)"
    return 1
  fi
  if ! sealed="$(seal "$file")"; then
    rm -f "$file" "$file.enc"
    return 1
  fi
  chmod 600 "$sealed" || { rm -f "$sealed"; return 1; }
  # The proof: open what is on the disk now, as a restore would.
  check="$(scratch)" || { rm -f "$sealed"; return 1; }
  if ! read_backup "$sealed" "$check" || ! cmp -s "$check/secrets.env" "$(tenant_secrets "$name")"; then
    rm -f "$sealed"
    warn "The backup of $name could not be read back, so it was thrown away"
    return 1
  fi
  rm -rf "$work" "$check"
  prune_backups "$name" || true
  printf '%s' "$sealed"
}

# read_backup FILE DIR: unpack into DIR and check the dump against its manifest. Returns 1 with
# a note when the file is not a whole backup.
read_backup() {
  local archive
  [ -r "$1" ] || { warn "Cannot read $1"; return 1; }
  archive="$(unseal "$1" "$2")" || return 1
  if ! tar -xzf "$archive" -C "$2"; then
    rm -f "$2/backup.tar.gz"
    warn "$1 is not a backup made by backup-tenant"
    return 1
  fi
  rm -f "$2/backup.tar.gz"
  if ! { [ -s "$2/db.dump" ] && [ -f "$2/manifest" ] && [ -f "$2/tenant.env" ] && [ -s "$2/secrets.env" ]; }; then
    warn "$1 is not a backup made by backup-tenant"
    return 1
  fi
  if [ "$(openssl dgst -sha256 "$2/db.dump" | awk '{print $NF}')" != "$(get_var "$2/manifest" sha256)" ]; then
    warn "$1 is damaged: the database dump does not match its checksum"
    return 1
  fi
}

# open_backup FILE DIR: the same, ending the command when it cannot be read
open_backup() { read_backup "$1" "$2" || fail "Cannot use $1"; }
