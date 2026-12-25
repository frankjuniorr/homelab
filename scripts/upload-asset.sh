#!/usr/bin/env bash
# Upload (or replace) a file in the public Garage bucket on netuno → https://assets.<domain>/<name>
# Usage: just upload-asset <file> [name]      (name may include folders: homelab-branding/logo-dark.png)
#        just upload-asset <directory> [prefix] (sends every file in it, keeping subfolders)
# The bucket is public: never send anything private.
set -euo pipefail

file=${1:?usage: upload-asset.sh <file|directory> [name]}
file=${file/#\~/$HOME}
name=${2:-$(basename "$file")}
root=$(cd "$(dirname "$0")/.." && pwd)

if [[ -d $file ]]; then
  dir=${file%/}
  prefix=${2:-$(basename "$dir")}
  # One call per file; fd 3 keeps the list away from the ssh of each call. Hidden files are skipped.
  while IFS= read -r -d '' -u 3 f; do
    "$0" "$f" "$prefix/${f#"$dir"/}"
  done 3< <(find "$dir" -type f ! -path '*/.*' -print0)
  exit
fi

[[ -f $file ]] || { echo "file not found: $file" >&2; exit 1; }
segment='[A-Za-z0-9][A-Za-z0-9._-]*'
[[ $name =~ ^$segment(/$segment)*$ ]] || { echo "invalid name: $name" >&2; exit 1; }

image=rclone/rclone:$(sed -n 's/^garage_rclone_image_version: *"\([^"]*\)".*/\1/p' "$root/stacks/group_vars/all/stacks.yml")
domain=$(sed -n 's/^homelab_domain: *"\{0,1\}\([^" #]*\).*/\1/p' "$root/stacks/group_vars/all/vars.yml")

# Runs on netuno. The key is read from Garage and handed to rclone through the environment, never on a
# command line; the file arrives on stdin, so nothing is written to the host's disk.
remote='set -eu
info=$(docker exec garage /garage key info assets --show-secret)
export RCLONE_CONFIG_GARAGE_ACCESS_KEY_ID=$(echo "$info" | sed -n "s/^Key ID: *//p")
export RCLONE_CONFIG_GARAGE_SECRET_ACCESS_KEY=$(echo "$info" | sed -n "s/^Secret key: *//p")
exec docker run --rm -i --network garage_default \
  -e RCLONE_CONFIG= -e RCLONE_CONFIG_GARAGE_TYPE=s3 -e RCLONE_CONFIG_GARAGE_PROVIDER=Other \
  -e RCLONE_CONFIG_GARAGE_ENDPOINT=http://garage:3900 -e RCLONE_CONFIG_GARAGE_REGION=garage \
  -e RCLONE_CONFIG_GARAGE_FORCE_PATH_STYLE=true \
  -e RCLONE_CONFIG_GARAGE_ACCESS_KEY_ID -e RCLONE_CONFIG_GARAGE_SECRET_ACCESS_KEY \
  "$2" rcat --s3-no-check-bucket "garage:assets/$1"'

# $name and $image are validated above / come from the repo, so they are safe inside the remote command line.
ssh netuno "sudo sh -c '$remote' sh '$name' '$image'" < "$file"

echo "https://assets.$domain/$name"
