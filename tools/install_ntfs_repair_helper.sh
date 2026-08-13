#!/usr/bin/env bash
set -euo pipefail

script_dir="$(dirname "$(readlink -f "$0")")"
helper_source="$script_dir/ntfs_repair_helper.py"
rule_source="$script_dir/polkit/49-litchi-ntfs-repair.rules"

if [[ "$(id -u)" -ne 0 ]]; then
  exec pkexec "$0" "$@"
fi

if [[ ! -x /usr/bin/ntfsfix ]]; then
  echo "未找到 /usr/bin/ntfsfix，请先安装 ntfs-3g。" >&2
  exit 1
fi

caller_uid="${PKEXEC_UID:-${SUDO_UID:-}}"
if [[ ! "$caller_uid" =~ ^[0-9]+$ ]] || [[ "$caller_uid" -eq 0 ]]; then
  echo "无法确认发起安装的普通用户，拒绝创建免密规则。" >&2
  exit 1
fi
caller_user="$(/usr/bin/getent passwd "$caller_uid" | /usr/bin/cut -d: -f1)"
if [[ ! "$caller_user" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "发起安装的用户名无效，拒绝创建免密规则。" >&2
  exit 1
fi

temporary_rule="$(/usr/bin/mktemp)"
/usr/bin/sed "s/__LITCHI_AUTHORIZED_USER__/$caller_user/g" "$rule_source" > "$temporary_rule"

/usr/bin/install -d -o root -g root -m 0755 /usr/local/libexec
/usr/bin/install -o root -g root -m 0755 "$helper_source" /usr/local/libexec/litchi-ntfs-repair
/usr/bin/install -o root -g root -m 0644 "$temporary_rule" /etc/polkit-1/rules.d/49-litchi-ntfs-repair.rules
/bin/rm -f "$temporary_rule"

echo "受限免密 NTFS 修复组件安装完成。"
